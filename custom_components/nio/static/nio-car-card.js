/**
 * nio-car-card — Lovelace card bundled with the NIO integration.
 *
 * Zero external dependencies (no card_mod / browser_mod / streamline-card):
 * vanilla custom elements, own popup overlay, ha-form based visual editor.
 * Entities are resolved from the selected device via the entity registry
 * (matched by unique_id suffix), so renamed entity_ids keep working.
 */

const STATIC_BASE = "/nio_static";
const READ_ONLY_MODE = false;
const ENABLED_CONTROL_ACTIONS = new Set(["lock", "unlock", "unlock_start", "findme", "climate_on", "climate_off"]);
const CHECKIN_ENABLED = false;
const ASSET_VER = "9"; // bump when images under static/cars change (cache-buster)
const MANIFEST_URL = `${STATIC_BASE}/cars/cars_manifest.json?a=${ASSET_VER}`;

let _manifestPromise = null;
function fetchCarsManifest() {
  if (!_manifestPromise) {
    _manifestPromise = fetch(MANIFEST_URL).then((r) => {
      if (!r.ok) throw new Error(`cars_manifest.json HTTP ${r.status}`);
      return r.json();
    });
  }
  return _manifestPromise;
}

let _registryPromise = null;
function fetchEntityRegistry(hass) {
  if (!_registryPromise) {
    _registryPromise = hass.callWS({ type: "config/entity_registry/list" });
  }
  return _registryPromise;
}

/** unique_id is `<vehicle_id>_<key>`; match longest key first to avoid
 *  `remaining_range` swallowing `remaining_actual_range`. */
const ENTITY_KEYS = [
  "range_achievement_rate", "remaining_actual_range", "remaining_range",
  "battery", "charging", "vehicle_state", "driving", "sleeping",
  "door", "window", "lock", "refresh", "location", "mileage", "fota_version",
  "charging_power", "charging_current", "charging_voltage", "charging_limit",
  "inside_temperature", "outside_temperature", "connected", "cdc_connected", "adc_connected",
  "last_fetch_time", "soc_sample_time", "tyre_sample_time", "door_sample_time",
  "window_sample_time", "hvac_sample_time", "exterior_sample_time",
  "position_sample_time", "heating_sample_time",
  ...["front_left", "front_right", "rear_left", "rear_right"].flatMap((corner) => [
    `tyre_pressure_${corner}`, `tyre_temperature_${corner}`, `seat_heat_${corner}`,
    `door_ajar_${corner}_status`,
  ]),
  "steering_wheel_heat", "engine_hood_ajar_status", "tailgate_ajar_status",
  "second_charge_port_ajar_status", "sunroof_position", "air_conditioner_state",
  "battery_preheat_state", "battery_warmup_state", "driving_mode", "remote_park_mode",
  "order_total", "orders_coverage", "orders_last_sync", "swap_count", "swap_total_cost", "maintenance_count",
  "observed_daily_distance", "measured_consumption", "consumption_segment_count", "model_sample_count",
  "predicted_consumption", "model_training_error", "model_status", "journey_count", "latest_journey_distance",
  "history_point_count", "maintenance_state", "maintenance_item_count", "charger_type", "v2l_power",
  "pet_mode", "camping_mode", "power_hold_mode", "defender_mode", "remote_video_state", "child_presence_state",
  "head_light_state", "parking_light_left_state", "parking_light_right_state", "day_running_light_state",
  "low_voltage_battery_soc", "low_voltage_battery_voltage", "fridge_temperature", "fridge_state",
  "access_token_expiry", "refresh_token_expiry", "response_time", "swap_top_station", "orders_backfill_stalled", "controls_enabled",
  "model_validation_mae", "model_validation_count", "model_empirical_90_error", "model_validation_status",
  "continuous_days", "checkin_credit", "checkin_status", "checkin_attempt_day", "checked_in_today", "tyre_pressure_alert",
  "gear", "speed", "parking_active_feature", "mirror_front_left", "mirror_front_right", "sunroof_shade_position",
  "cabin_pm25", "cabin_filter_active", "overheat_protection_state", "defrost_state",
  ...["front_left", "front_right", "rear_left", "rear_right"].flatMap((corner) => [
    `window_position_${corner}`, `seat_vent_${corner}`,
  ]),
].sort((a, b) => b.length - a.length);

async function resolveDeviceEntities(hass, deviceId) {
  const registry = await fetchEntityRegistry(hass);
  const mine = registry.filter((e) => e.device_id === deviceId && !e.disabled_by);
  const map = {};
  for (const entry of mine) {
    const uid = entry.unique_id || "";
    for (const key of ENTITY_KEYS) {
      if (!map[key] && uid.endsWith(`_${key}`)) {
        map[key] = entry.entity_id;
        break;
      }
    }
  }
  return map;
}

function fireEvent(node, type, detail) {
  node.dispatchEvent(
    new CustomEvent(type, { detail, bubbles: true, composed: true })
  );
}

function formatState(hass, entityId) {
  const st = hass.states[entityId];
  if (!st || ["unknown", "unavailable"].includes(st.state)) return "—";
  if (typeof hass.formatEntityState === "function") {
    return hass.formatEntityState(st);
  }
  const unit = st.attributes.unit_of_measurement;
  return unit ? `${st.state} ${unit}` : st.state;
}

/* ------------------------------------------------ service-orders helpers */

const ORDER_TYPE_ICONS = {
  pe_shaman: "mdi:ev-station",
  pe_shaman_change: "mdi:battery-sync",
  service_pe_discharge: "mdi:transmission-tower-export",
  battery_flexible_upgrade: "mdi:battery-plus-variant",
  nsom_so_maintenance: "mdi:wrench-clock",
  nsom_so_chauffeur: "mdi:account-tie",
  chauffeur_vehicle_delivery: "mdi:car-arrow-right",
  so_case_accident: "mdi:car-emergency",
};
const ORDER_TYPE_NAMES = {
  pe_shaman: "充电",
  pe_shaman_change: "换电",
  service_pe_discharge: "放电",
  battery_flexible_upgrade: "灵活升级",
  nsom_so_maintenance: "一键维保",
  nsom_so_chauffeur: "驾享服务",
  chauffeur_vehicle_delivery: "一键送车",
  so_case_accident: "事故报案",
};
// Canonical order of the 8 service types — drives the filter menu.
const ORDER_TYPE_ORDER = Object.keys(ORDER_TYPE_NAMES);
function orderTypeName(o) {
  return o.orderName || ORDER_TYPE_NAMES[o.orderType] || o.orderType || "订单";
}
// Unified cost: prefer the server's amount, fall back to a swap's priceCash.
function orderAmount(o) {
  return o.amount != null ? o.amount : o.priceCash;
}
// Per-type counts over non-cancelled orders (first-seen order preserved), and
// the total spend — both computed client-side so the header scales to all 8
// service types and to the unified amount.
function typeCounts(orders) {
  const m = new Map();
  for (const o of orders) {
    if (orderStatusCat(o.orderStatusName) === "cancelled") continue;
    const t = o.orderType || "?";
    if (!m.has(t)) m.set(t, { name: orderTypeName(o), count: 0 });
    m.get(t).count++;
  }
  return [...m.values()];
}
function totalSpend(orders) {
  return orders.reduce((s, o) => {
    if (orderStatusCat(o.orderStatusName) === "cancelled") return s;
    return s + (orderAmount(o) || 0);
  }, 0);
}

const CST_OFFSET_MS = 8 * 3600 * 1000; // orders are billed/grouped in China time

// Month as one integer (year*12 + 0-based month) in China time, so prev/next is
// ±1 and clamping to the data range is trivial.
function monthIndexCN(ms) {
  const d = new Date(ms + CST_OFFSET_MS);
  return d.getUTCFullYear() * 12 + d.getUTCMonth();
}
function monthLabelCN(idx) {
  return `${Math.floor(idx / 12)} 年 ${(idx % 12) + 1} 月`;
}
function dateTimeCN(ms) {
  const d = new Date(ms + CST_OFFSET_MS);
  const p = (n) => String(n).padStart(2, "0");
  return `${d.getUTCFullYear()}-${p(d.getUTCMonth() + 1)}-${p(d.getUTCDate())} ${p(d.getUTCHours())}:${p(d.getUTCMinutes())}`;
}
// Badge category derived from the NIO status text (which is shown verbatim).
function orderStatusCat(name) {
  name = name || "";
  if (name.includes("取消")) return "cancelled";
  if (name.includes("待支付") || name.includes("未支付")) return "pending";
  if (name.includes("已支付")) return "paid";
  if (name.includes("完成")) return "done"; // e.g. 灵活升级「服务已完成」
  return "neutral";
}
function moneyCN(order) {
  if (order.payDesc) return order.payDesc;
  const a = orderAmount(order);
  return a != null ? `¥ ${a}` : "—";
}
// Escape server-sourced order text before injecting into innerHTML.
function esc(s) {
  return String(s == null ? "" : s).replace(
    /[&<>"]/g,
    (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c])
  );
}

/* ---------------------------------------------------------------- card */

class NioCarCard extends HTMLElement {
  static getConfigElement() {
    return document.createElement("nio-car-card-editor");
  }

  static getStubConfig() {
    return { model: "ec6", color: "cloud_white" };
  }

  setConfig(config) {
    this._config = config || {};
    this._entities = null;
    this._resolving = false;
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    if (this._config?.device_id && !this._entities && !this._resolving) {
      this._resolving = true;
      resolveDeviceEntities(hass, this._config.device_id)
        .then((map) => {
          this._entities = map;
          this._render();
        })
        .catch(() => {
          this._resolving = false;
        });
    }
    this._updateStates();
  }

  getCardSize() {
    return 4;
  }

  // "auto" lets the sections grid size the card to its real content height
  // instead of forcing a fixed row count (which created the gap below the car)
  getLayoutOptions() {
    return { grid_rows: "auto", grid_columns: "full", grid_min_rows: 3 };
  }

  _imageUrl() {
    if (this._config.image) return this._config.image; // manual override wins
    const model = this._config.model || "ec6";
    const color = this._config.color || "cloud_white";
    return `${STATIC_BASE}/cars/${model}_${color}.webp?a=${ASSET_VER}`;
  }

  _title() {
    if (this._config.name) return this._config.name;
    const model = (this._config.model || "EC6").toUpperCase();
    return `NIO ${model}`;
  }

  // bar title sits next to the brand logo, so drop a leading "NIO " to avoid
  // showing the marque twice (logo + word). Popup keeps the full _title().
  _nameOnly() {
    return this._title().replace(/^NIO\s+/i, "");
  }

  _render() {
    if (!this.shadowRoot) this.attachShadow({ mode: "open" });
    const cfg = this._config || {};
    // Backdrop: chosen RGB (default neutral studio grey) × a black/white
    // luminosity gradient (light top-left → dark bottom-right + soft
    // highlight behind the car) — replicates the official studio look.
    const rgb = (value, fallback) => Array.isArray(value) && value.length === 3
      ? value.map((v) => Number.isFinite(Number(v)) ? Math.max(0, Math.min(255, Number(v))) : 0)
      : fallback;
    const baseRgb = rgb(cfg.bg_color, [228, 229, 231]).join(",");
    const useGradient = cfg.bg_gradient !== false;
    let bgImage;
    if (cfg.bg_image) {
      bgImage = "";
    } else if (useGradient) {
      bgImage =
        `background-color: rgb(${baseRgb});` +
        `background-image:` +
        ` linear-gradient(135deg, rgba(255,255,255,.55) 0%, rgba(255,255,255,0) 42%, rgba(0,0,0,.32) 100%),` +
        ` radial-gradient(ellipse 70% 45% at 50% 32%, rgba(255,255,255,.22), rgba(255,255,255,0) 70%);`;
    } else {
      bgImage = Array.isArray(cfg.bg_color)
        ? `background: rgb(${baseRgb});`
        : `background: var(--card-background-color);`;
    }
    const barRgb = rgb(cfg.bar_color, [0, 0, 0]);
    const opacity = Number(cfg.bar_opacity ?? 40);
    const barOpacity = (Number.isFinite(opacity) ? Math.max(0, Math.min(100, opacity)) : 40) / 100;
    // readable foreground on light vs dark bar colors
    const lum = 0.299 * barRgb[0] + 0.587 * barRgb[1] + 0.114 * barRgb[2];
    const barFg = lum > 150 ? "#1c1c1c" : "#ffffff";
    const showLabels = cfg.show_labels !== false;
    // Bottom bar consolidated to 3 glyphs so it never clips on narrow / mobile
    // widths: motion-state (sleep>drive>park), security (door+window+lock), and
    // orders. Battery moved out to its own badge over the car (top-right).
    const iconItems = [
      { key: "state" },
      { key: "security" },
      ...(cfg.show_orders !== false ? [{ key: "orders", static: true, icon: "mdi:order-bool-descending-variant", label: "账单" }] : []),
    ];
    this.shadowRoot.innerHTML = `
      <style>
        ha-card { overflow: hidden; position: relative; padding: 0; }
        /* backdrop lives on an inner div so themes / card-mod rules that
           force ha-card background (often !important) cannot override it.
           Height flows from content (car image + bar) — no fixed aspect
           ratio, so there is never letterbox gap above or below the car. */
        .canvas { position: relative; display: flex; flex-direction: column; ${bgImage} }
        .img-wrap { width: 100%; cursor: pointer; font-size: 0; }
        .img-wrap img { width: 100%; height: auto; display: block;
                        box-sizing: border-box; padding: 3% 3%; }
        /* Battery promoted to a hero badge over the car (top-right). Dark
           translucent pill reads on both the light studio backdrop and a custom
           bg image; tapping it opens the battery's native history. */
        .batt-badge { position: absolute; top: 10px; right: 12px; z-index: 2;
                      display: flex; align-items: center; gap: 4px; line-height: 1;
                      cursor: pointer; padding: 4px 10px; border-radius: 14px;
                      background: rgba(0,0,0,.30);
                      backdrop-filter: blur(4px); -webkit-backdrop-filter: blur(4px);
                      color: #fff; font-size: 13px; font-weight: 600; }
        .batt-badge ha-icon { --mdc-icon-size: 18px; }
        .batt-badge.alert { color: var(--error-color, #ff5252); }
        .bar { flex: 0 0 auto;
               display: flex; align-items: center; justify-content: space-between;
               padding: 8px 16px; box-sizing: border-box;
               background: rgba(${barRgb.join(",")}, ${barOpacity});
               backdrop-filter: blur(5px); -webkit-backdrop-filter: blur(5px);
               color: ${barFg}; cursor: pointer; }
        /* brand logo + name + range share one line, one weight, one size —
           a single baseline so nothing drifts. The logo is the map-marker
           glyph used as a mask, filled with the bar's foreground colour so it
           tracks light/dark bars automatically. */
        .title { display: flex; align-items: center; gap: 7px;
                 font-size: 16px; font-weight: 500; white-space: nowrap; }
        .brand { flex: none; width: 20px; height: 20px; background-color: currentColor;
                 -webkit-mask: url(${STATIC_BASE}/nio_brand.png?a=${ASSET_VER}) no-repeat center / contain;
                 mask: url(${STATIC_BASE}/nio_brand.png?a=${ASSET_VER}) no-repeat center / contain; }
        .title .range { margin-left: 5px; opacity: .92; }
        .icons { display: flex; gap: 14px; }
        .icon-item { display: flex; flex-direction: column; align-items: center; min-width: 34px; }
        .icon-item ha-icon { --mdc-icon-size: 22px; color: ${barFg}; }
        .icon-item.alert ha-icon { color: var(--error-color, #d83931); }
        .icon-item .lbl { font-size: 10px; margin-top: 1px; opacity: .9;
                          display: ${showLabels ? "block" : "none"}; }
        [role="button"]:focus-visible { outline:3px solid var(--primary-color); outline-offset:-3px; }
        .hint { padding: 24px 16px; color: var(--secondary-text-color); }
      </style>
      <ha-card>
        <div class="canvas">
        <div class="batt-badge" id="batt"><ha-icon icon="mdi:battery"></ha-icon><span class="bpct">—</span></div>
        <div class="img-wrap" id="img"><img src="${esc(this._imageUrl())}" alt="车辆渲染图"></div>
        <div class="bar" id="bar">
          <span class="title"><span class="brand"></span><span>${esc(this._nameOnly())}</span><span class="range" id="range"></span></span>
          <div class="icons">
            ${iconItems
              .map(
                (it) =>
                  `<div class="icon-item${it.static ? " static" : ""}" id="ic_${it.key}"${
                    it.static ? ` title="${it.label}"` : ""
                  }>
                     <ha-icon icon="${it.icon || "mdi:help-circle-outline"}"></ha-icon>
                     <span class="lbl">${it.label || ""}</span>
                   </div>`
              )
              .join("")}
          </div>
        </div>
        </div>
        ${
          this._config.device_id
            ? ""
            : `<div class="hint">未选择车辆——编辑卡片，在「车辆」里选中你的 NIO 设备。</div>`
        }
      </ha-card>
    `;
    if (cfg.bg_image) {
      const canvas = this.shadowRoot.querySelector(".canvas");
      canvas.style.backgroundImage = `url(${JSON.stringify(String(cfg.bg_image))})`;
      canvas.style.backgroundPosition = "center";
      canvas.style.backgroundSize = "cover";
    }
    const open = () => this._openPopup();
    this.shadowRoot.getElementById("img").addEventListener("click", open);
    this.shadowRoot.getElementById("bar").addEventListener("click", open);
    for (const [id, label] of [["img", "车辆概览"], ["bar", "车辆概览"], ["batt", "电池详情"],
      ["ic_state", "车辆状态详情"], ["ic_security", "门窗安全详情"], ["ic_orders", "服务账单"]]) {
      const control = this.shadowRoot.getElementById(id);
      if (!control) continue;
      control.tabIndex = 0;
      control.setAttribute("role", "button");
      control.setAttribute("aria-label", label);
      control.addEventListener("keydown", (event) => {
        if (event.target === control && ["Enter", " "].includes(event.key)) {
          event.preventDefault();
          event.stopPropagation();
          control.click();
        }
      });
    }
    // Each glyph drills into its OWN detail (stopPropagation so the click doesn't
    // also trigger the bar/image full-overview popup). Single entities (battery)
    // jump to native more-info with its history chart; the consolidated glyphs
    // (state, security) open a focused popup listing their constituent entities.
    const batt = this.shadowRoot.getElementById("batt");
    if (batt)
      batt.addEventListener("click", (e) => {
        e.stopPropagation();
        if (this._entities?.battery)
          fireEvent(this, "hass-more-info", { entityId: this._entities.battery });
      });
    const wire = (id, fn) => {
      const el = this.shadowRoot.getElementById(id);
      if (el)
        el.addEventListener("click", (e) => {
          e.stopPropagation();
          fn();
        });
    };
    wire("ic_state", () => this._openPopup("state"));
    wire("ic_security", () => this._openPopup("security"));
    wire("ic_orders", () => this._openOrdersPopup());
    this._updateStates();
  }

  /* The popup is mounted on document.body, NOT inside the card's shadow DOM:
   * themes that put transform/backdrop-filter on ha-card turn the card into
   * the containing block for position:fixed, clipping the dialog to the card. */
  _openPopup(focus) {
    if (!this._entities || !this._hass) return;
    this._popupFocus = focus || null;
    this._closePopup();
    const ov = document.createElement("div");
    ov.className = "nio-cc-overlay";
    ov.innerHTML = `
      <style>
        .nio-cc-overlay { position: fixed; inset: 0; z-index: 10000; display: flex;
                          align-items: center; justify-content: center;
                          background: rgba(0,0,0,.45); }
        /* Mirror HA's more-info dialog chrome: rounded surface, close on the LEFT,
           a device breadcrumb above a large title, an action icon on the right. */
        .nio-cc-dialog { background: var(--ha-dialog-surface-background, var(--card-background-color, #fff));
                         backdrop-filter: blur(18px); -webkit-backdrop-filter: blur(18px);
                         color: var(--primary-text-color, #1c1c1c);
                         border-radius: var(--ha-dialog-border-radius, 28px);
                         width: min(480px, 94vw); max-height: 88vh; overflow-y: auto;
                         box-shadow: 0 8px 32px rgba(0,0,0,.35);
                         font-family: var(--mdc-typography-font-family, Roboto, system-ui, sans-serif); }
        .nio-cc-head { display: flex; align-items: center; gap: 6px; padding: 12px 12px 8px; }
        .nio-cc-head .icobtn { color: var(--primary-text-color); cursor: pointer; flex: none;
                               --mdc-icon-size: 24px; padding: 6px; border-radius: 50%; }
        .nio-cc-head .icobtn:hover { background: var(--secondary-background-color); }
        .nio-cc-titles { flex: 1; min-width: 0; line-height: 1.25; }
        .nio-cc-titles .dev { font-size: 13px; color: var(--secondary-text-color);
                              white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
        .nio-cc-titles .ttl { font-size: 22px; font-weight: 400;
                              white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
        .nio-cc-body { padding: 8px 12px 16px; }
        .nio-cc-body h3 { font-size: 14px; font-weight: 500; margin: 16px 8px 2px;
                          color: var(--secondary-text-color); }
        .nio-cc-body h3:first-child { margin-top: 4px; }
        /* native more-info member row: state-coloured icon + name/time + value */
        .nio-cc-row { display: flex; align-items: center; gap: 16px; padding: 10px 8px;
                      cursor: pointer; border-radius: 12px; }
        .nio-cc-row:hover { background: var(--secondary-background-color); }
        .nio-cc-row ha-state-icon { width: 24px; height: 24px; flex: none;
                      --mdc-icon-size: 24px; color: var(--state-icon-color, var(--primary-text-color)); }
        .nio-cc-row .meta { flex: 1; min-width: 0; line-height: 1.3; }
        .nio-cc-row .nm { font-size: 15px; color: var(--primary-text-color);
                          white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
        .nio-cc-row .rt { font-size: 12px; color: var(--secondary-text-color); }
        .nio-cc-row .val { font-size: 15px; color: var(--secondary-text-color); white-space: nowrap; }
      </style>
      <div class="nio-cc-dialog">
        <div class="nio-cc-head">
          <ha-icon icon="mdi:close" class="icobtn nio-cc-close"></ha-icon>
          <div class="nio-cc-titles">
            <div class="dev">${esc(this._title())}</div>
            <div class="ttl">${esc({ state: "车辆状态", security: "安防细节" }[this._popupFocus] || "概览")}</div>
          </div>
          <ha-icon icon="mdi:refresh" class="icobtn nio-cc-refresh" title="数据刷新"></ha-icon>
        </div>
        <div class="nio-cc-body"></div>
      </div>
    `;
    ov.addEventListener("click", (e) => {
      if (e.target === ov) this._closePopup();
    });
    ov.querySelector(".nio-cc-close").addEventListener("click", () => this._closePopup());
    ov.querySelector(".nio-cc-refresh").addEventListener("click", () => {
      const ent = this._entities?.refresh;
      if (ent && this._hass) this._hass.callService("button", "press", { entity_id: ent });
    });
    document.body.appendChild(ov);
    this._overlay = ov;
    this._renderPopupBody();
  }

  _closePopup() {
    if (this._overlay) {
      this._overlay.remove();
      this._overlay = null;
    }
  }

  disconnectedCallback() {
    this._closePopup();
    this._closeOrdersPopup();
  }

  _renderPopupBody() {
    if (!this._hass || !this._entities || !this._overlay) return;
    const E = this._entities;
    const allSections = [
      {
        key: "state",
        title: "车辆状态",
        rows: [["车辆状态", E.vehicle_state], ["驾驶状态", E.driving], ["睡眠状态", E.sleeping]],
      },
      {
        key: "energy",
        title: "能源与续航",
        rows: [
          ["电池电量", E.battery],
          ["充电状态", E.charging],
          ["续航(CLTC)", E.remaining_range],
          ["续航(实际)", E.remaining_actual_range],
          ["续航达成率", E.range_achievement_rate],
        ],
      },
      { key: "security", title: "安防细节", rows: [["车门状态", E.door], ["车窗状态", E.window], ["车锁状态", E.lock]] },
    ];
    // Icon-focused open → just that section; image/title open → the full overview.
    const sections = this._popupFocus
      ? allSections.filter((s) => s.key === this._popupFocus)
      : allSections;
    // In a focused (single-icon) popup the header already names the group, so the
    // section title would just be the same words twice — drop it there.
    const showTitle = !this._popupFocus;
    const hass = this._hass;
    const body = this._overlay.querySelector(".nio-cc-body");
    const rowHtml = (label, ent) => `
      <div class="nio-cc-row" data-entity="${ent}">
        <ha-state-icon></ha-state-icon>
        <div class="meta"><div class="nm">${esc(label)}</div><ha-relative-time class="rt"></ha-relative-time></div>
        <div class="val">${esc(formatState(hass, ent))}</div>
      </div>`;
    body.innerHTML = sections
      .map(
        (s) => `
        ${showTitle ? `<h3>${esc(s.title)}</h3>` : ""}
        ${s.rows.filter(([, ent]) => ent).map(([label, ent]) => rowHtml(label, ent)).join("")}`
      )
      .join("");
    // Hydrate the native elements (state-coloured icon + "x ago") and wire each
    // row to open the real native more-info — exactly the dialog it imitates.
    body.querySelectorAll(".nio-cc-row").forEach((row) => {
      const ent = row.dataset.entity;
      const st = hass.states[ent];
      const si = row.querySelector("ha-state-icon");
      if (si) {
        si.hass = hass;
        si.stateObj = st;
      }
      const rt = row.querySelector("ha-relative-time");
      if (rt && st) {
        rt.hass = hass;
        rt.datetime = new Date(st.last_changed);
      }
      row.addEventListener("click", () => {
        this._closePopup();
        fireEvent(this, "hass-more-info", { entityId: ent });
      });
    });
  }

  /* ---- billing popup: own overlay, data via the nio.get_service_orders
   * response service. Month nav + single-order paging are client-side over the
   * one fetched list, so opening costs exactly one service call. */
  _openOrdersPopup() {
    if (!this._config?.device_id || !this._hass) return;
    this._closeOrdersPopup();
    const ov = document.createElement("div");
    ov.className = "nio-ord-overlay";
    ov.innerHTML = `
      <style>
        /* Top-anchored (not vertically centred): the dialog grows/shrinks at the
           BOTTOM as months gain/lose orders, so the header + month-switch arrows
           stay put — you can click ‹ › repeatedly without the target moving. */
        .nio-ord-overlay { position: fixed; inset: 0; z-index: 10000; display: flex;
                           align-items: flex-start; justify-content: center;
                           padding: 6vh 0; box-sizing: border-box; background: rgba(0,0,0,.45); }
        .nio-ord-dialog { position: relative;
                          background: var(--ha-dialog-surface-background, var(--card-background-color, #fff));
                          backdrop-filter: blur(18px); -webkit-backdrop-filter: blur(18px);
                          color: var(--primary-text-color, #1c1c1c);
                          border-radius: var(--ha-dialog-border-radius, 28px);
                          width: min(480px, 94vw); max-height: 88vh; overflow-y: auto;
                          box-shadow: 0 8px 32px rgba(0,0,0,.35);
                          font-family: var(--mdc-typography-font-family, Roboto, system-ui, sans-serif); }
        /* native more-info chrome: close left, device breadcrumb + title, actions right */
        .nio-ord-head { display: flex; align-items: center; gap: 6px; padding: 12px 12px 6px; }
        .nio-ord-head .icobtn { color: var(--primary-text-color); cursor: pointer; flex: none;
                                --mdc-icon-size: 24px; padding: 6px; border-radius: 50%; }
        .nio-ord-head .icobtn:hover { background: var(--secondary-background-color); }
        .nio-ord-head .nio-ord-filter.active { color: var(--primary-color); }
        .nio-ord-titles { flex: 1; min-width: 0; line-height: 1.25; }
        .nio-ord-titles .dev { font-size: 13px; color: var(--secondary-text-color);
                               white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
        .nio-ord-titles .ttl { font-size: 22px; font-weight: 400;
                               white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
        .nio-ord-body { padding: 4px 16px 14px; }
        .nio-ord-loading, .nio-ord-empty { padding: 28px 4px; text-align: center;
                          color: var(--secondary-text-color); font-size: 14px; line-height: 1.6; }
        .nio-ord-sum { padding: 6px 0 12px; border-bottom: 1px solid var(--divider-color); }
        .nio-ord-sum .typecounts { display: flex; flex-wrap: wrap; gap: 6px 14px;
                       font-size: 13px; color: var(--secondary-text-color); }
        .nio-ord-sum .typecounts b { color: var(--primary-text-color); font-weight: 600; }
        .nio-ord-sum .total { margin-top: 9px; font-size: 13px; color: var(--secondary-text-color); }
        .nio-ord-sum .total b { color: var(--primary-text-color); font-weight: 600; }
        .nio-ord-month { display: flex; align-items: center; justify-content: space-between; padding: 16px 0 4px; }
        .nio-ord-month .mlabel { text-align: center; font-size: 16px; font-weight: 600; flex: 1; }
        .nio-ord-month .msub { font-size: 12px; font-weight: 400; color: var(--secondary-text-color);
                       margin-top: 4px; line-height: 1.5; }
        .nav-btn { background: none; border: none; cursor: pointer; font-size: 22px; line-height: 1;
                   color: var(--primary-color, #03a9f4); padding: 4px 12px; border-radius: 6px; }
        .nav-btn:disabled { color: var(--disabled-text-color, #c2c2c2); cursor: default; }
        /* Reserve a steady height ~one swap order tall, so swap/maintenance/empty
           months match (no gap); a taller flexible-upgrade order just extends
           downward. The top anchor keeps the arrows fixed regardless. */
        .nio-ord-detail { min-height: 200px; }
        .onav { display: flex; align-items: center; justify-content: space-between;
                font-size: 13px; color: var(--secondary-text-color); margin-top: 6px; }
        .ocard { margin: 10px 0 6px; padding: 16px 16px 18px; border-radius: 10px;
                 background: var(--secondary-background-color, #f4f4f4); }
        .ocard .ohead { display: flex; align-items: center; justify-content: space-between; gap: 10px; }
        .ocard .otype { display: flex; align-items: center; gap: 7px; font-size: 15px; font-weight: 600; }
        .ocard .otype ha-icon { --mdc-icon-size: 20px; }
        .obadge { font-size: 12px; padding: 3px 10px; border-radius: 10px; white-space: nowrap; }
        .obadge.cat-paid, .obadge.cat-done { background: rgba(46,125,50,.15); color: #2e7d32; }
        .obadge.cat-pending { background: rgba(245,124,0,.15); color: #e8740c; }
        .obadge.cat-cancelled { background: rgba(120,120,120,.18); color: var(--secondary-text-color); }
        .obadge.cat-neutral { background: var(--divider-color); color: var(--secondary-text-color); }
        .ocard.cat-cancelled .otype, .ocard.cat-cancelled .amt { text-decoration: line-through; opacity: .65; }
        /* empty month: keep the popup from collapsing — a blank card the rough
           height of a populated one, with the message centred. */
        .ocard.ord-empty { display: flex; align-items: center; justify-content: center;
                           min-height: 184px; color: var(--secondary-text-color); font-size: 14px; }
        .orow { display: flex; align-items: flex-start; gap: 7px; margin-top: 14px;
                font-size: 13.5px; line-height: 1.45; color: var(--secondary-text-color); }
        .orow ha-icon { --mdc-icon-size: 17px; flex: none; margin-top: 1px; }
        .orow.money { align-items: baseline; justify-content: space-between; margin-top: 16px; }
        .orow .amt { font-size: 17px; font-weight: 600; color: var(--primary-text-color); }
        .orow .ono { font-size: 11px; color: var(--secondary-text-color); }
        .ocard .ofee { margin-top: 12px; font-size: 12px; line-height: 1.5; color: var(--secondary-text-color); }
      </style>
      <div class="nio-ord-dialog">
        <div class="nio-ord-head">
          <ha-icon icon="mdi:close" class="icobtn nio-ord-close"></ha-icon>
          <div class="nio-ord-titles">
            <div class="dev">${esc(this._title())}</div>
            <div class="ttl">账单 / 订单</div>
          </div>
          <ha-icon icon="mdi:filter-variant" class="icobtn nio-ord-filter" title="筛选订单类型"></ha-icon>
          <ha-icon icon="mdi:refresh" class="icobtn nio-ord-refresh" title="订单刷新"></ha-icon>
        </div>
        <div class="nio-ord-body"><div class="nio-ord-loading">加载中…</div></div>
      </div>
    `;
    ov.addEventListener("click", (e) => { if (e.target === ov) this._closeOrdersPopup(); });
    ov.querySelector(".nio-ord-close").addEventListener("click", () => this._closeOrdersPopup());
    ov.querySelector(".nio-ord-refresh").addEventListener("click", () => this._fetchOrders(true));
    const fbtn = ov.querySelector(".nio-ord-filter");
    fbtn.addEventListener("click", (e) => {
      e.stopPropagation();
      this._openOrdFilter(fbtn);
    });
    this._ordFilter = null;
    document.body.appendChild(ov);
    this._ordOverlay = ov;
    this._fetchOrders(false);
  }

  _closeOrdersPopup() {
    this._closeOrdFilter();
    if (this._ordOverlay) {
      this._ordOverlay.remove();
      this._ordOverlay = null;
    }
  }

  _closeOrdFilter() {
    if (this._ordFilterMenu) {
      this._ordFilterMenu.remove();
      this._ordFilterMenu = null;
    }
  }

  _syncFilterIcon() {
    const fi = this._ordOverlay && this._ordOverlay.querySelector(".nio-ord-filter");
    if (fi) fi.classList.toggle("active", !!this._ordFilter);
  }

  /* Order-type filter — a dropdown of the 8 service types, mounted on body so the
   * dialog's overflow:auto can't clip it. _ordFilter is a Set of selected types,
   * or null meaning "all". */
  _openOrdFilter(anchor) {
    this._closeOrdFilter();
    const all = (this._ord && this._ord.orders) || [];
    const cnt = {};
    for (const o of all) {
      if (orderStatusCat(o.orderStatusName) === "cancelled") continue;
      cnt[o.orderType] = (cnt[o.orderType] || 0) + 1;
    }
    const rect = anchor.getBoundingClientRect();
    const top = Math.round(rect.bottom + 6);
    const right = Math.max(8, Math.round(window.innerWidth - rect.right));
    const layer = document.createElement("div");
    layer.className = "nio-ofm-layer";
    layer.innerHTML = `
      <style>
        .nio-ofm-layer { position: fixed; inset: 0; z-index: 10001; }
        .nio-ofm { position: fixed; top: ${top}px; right: ${right}px; min-width: 200px; max-width: 252px;
                   background: var(--ha-dialog-surface-background, var(--card-background-color, #fff));
                   color: var(--primary-text-color); border-radius: 12px; padding: 6px;
                   box-shadow: 0 6px 24px rgba(0,0,0,.35);
                   font-family: var(--mdc-typography-font-family, Roboto, system-ui, sans-serif); }
        .nio-ofm .ofm-item { display: flex; align-items: center; gap: 10px; padding: 9px 10px;
                             cursor: pointer; border-radius: 8px; font-size: 14px; }
        .nio-ofm .ofm-item:hover { background: var(--secondary-background-color); }
        .nio-ofm .ofm-item ha-icon { --mdc-icon-size: 20px; flex: none; }
        .nio-ofm .ofm-item .nm { flex: 1; white-space: nowrap; }
        .nio-ofm .ofm-item .cnt { color: var(--secondary-text-color); font-size: 12px; }
        .nio-ofm .ofm-sep { height: 1px; background: var(--divider-color); margin: 4px 6px; }
      </style>
      <div class="nio-ofm">
        <div class="ofm-item ofm-all"><ha-icon></ha-icon><span class="nm">全部类型</span></div>
        <div class="ofm-sep"></div>
        ${ORDER_TYPE_ORDER.map(
          (t) => `
          <div class="ofm-item" data-type="${t}">
            <ha-icon></ha-icon><span class="nm">${esc(ORDER_TYPE_NAMES[t] || t)}</span>
            <span class="cnt">${cnt[t] || 0}</span>
          </div>`
        ).join("")}
      </div>
    `;
    layer.addEventListener("click", (e) => {
      if (e.target === layer) this._closeOrdFilter();
    });
    layer.querySelector(".ofm-all").addEventListener("click", () => {
      // toggle all <-> none, so "clear then pick a few" is two taps
      this._ordFilter = this._ordFilter ? null : new Set();
      this._afterFilterChange();
    });
    layer.querySelectorAll(".ofm-item[data-type]").forEach((it) => {
      it.addEventListener("click", () => {
        const t = it.dataset.type;
        const s = this._ordFilter ? new Set(this._ordFilter) : new Set(ORDER_TYPE_ORDER);
        if (s.has(t)) s.delete(t);
        else s.add(t);
        this._ordFilter = s.size === ORDER_TYPE_ORDER.length ? null : s;
        this._afterFilterChange();
      });
    });
    document.body.appendChild(layer);
    this._ordFilterMenu = layer;
    this._paintFilterMenu();
  }

  _paintFilterMenu() {
    const menu = this._ordFilterMenu;
    if (!menu) return;
    const sel = this._ordFilter;
    const allIco = menu.querySelector(".ofm-all ha-icon");
    if (allIco) {
      allIco.setAttribute("icon", !sel ? "mdi:checkbox-multiple-marked" : "mdi:checkbox-multiple-blank-outline");
      allIco.style.color = !sel ? "var(--primary-color)" : "var(--secondary-text-color)";
    }
    menu.querySelectorAll(".ofm-item[data-type]").forEach((it) => {
      const on = !sel || sel.has(it.dataset.type);
      const ico = it.querySelector("ha-icon");
      ico.setAttribute("icon", on ? "mdi:checkbox-marked" : "mdi:checkbox-blank-outline");
      ico.style.color = on ? "var(--primary-color)" : "var(--secondary-text-color)";
    });
  }

  _afterFilterChange() {
    this._ord.monthIdx = null; // months in range changed → re-anchor to current
    this._ord.orderIdx = 0;
    this._renderOrdersPopup();
    this._syncFilterIcon();
    this._paintFilterMenu();
  }

  async _fetchOrders(keepPos) {
    if (!this._ordOverlay) return;
    const body = this._ordOverlay.querySelector(".nio-ord-body");
    try {
      const res = await this._hass.callService(
        "nio",
        "get_service_orders",
        { device_id: this._config.device_id, include_cancelled: true },
        undefined,
        false,
        true
      );
      const data = (res && res.response) || {};
      const orders = data.orders || [];
      const prev = this._ord || {};
      this._ord = {
        summary: data.summary || {},
        coverage: data.coverage || "unknown",
        enabled: data.enabled !== false,
        orders,
        monthIdx: keepPos ? prev.monthIdx : null,
        orderIdx: keepPos ? prev.orderIdx || 0 : 0,
      };
      this._renderOrdersPopup();
    } catch (err) {
      body.innerHTML = `<div class="nio-ord-loading">加载失败：${esc(
        (err && err.message) || err
      )}<br>（需集成 v0.4.0+ 且订单已回填）</div>`;
    }
  }

  _renderOrdersPopup() {
    if (!this._ordOverlay || !this._ord) return;
    const body = this._ordOverlay.querySelector(".nio-ord-body");
    const all = this._ord.orders || [];
    if (!this._ord.enabled) {
      body.innerHTML = `<div class="nio-ord-empty">服务订单采集未启用，请在集成选项中启用低频同步。</div>`;
      return;
    }
    if (!all.length) {
      body.innerHTML = `<div class="nio-ord-empty">暂无服务订单。</div>`;
      return;
    }
    // Apply the order-type filter (null = all 8 types).
    const filter = this._ordFilter;
    const orders = filter ? all.filter((o) => filter.has(o.orderType)) : all;
    if (!orders.length) {
      body.innerHTML = `<div class="nio-ord-empty">没有符合筛选条件的订单。<br>点右上角筛选器调整。</div>`;
      return;
    }
    // Month range derives from the FILTERED set, so the arrows only span months
    // that still have matching orders.
    const monthsAll = orders.map((o) => monthIndexCN(o.createTime));
    const curMonth = monthIndexCN(Date.now());
    const minMonth = Math.min(...monthsAll);
    const maxMonth = Math.max(curMonth, ...monthsAll);
    if (this._ord.monthIdx == null)
      this._ord.monthIdx = Math.max(...monthsAll);
    this._ord.monthIdx = Math.min(Math.max(this._ord.monthIdx, minMonth), maxMonth);
    const mIdx = this._ord.monthIdx;
    const monthOrders = orders.filter((o) => monthIndexCN(o.createTime) === mIdx);
    if (this._ord.orderIdx >= monthOrders.length) this._ord.orderIdx = 0;
    const oIdx = this._ord.orderIdx;

    // Header: per-type counts (only types present) + total spend — scales to
    // all 8 service types and wraps. Month line: same, scoped to the month.
    const counts = typeCounts(orders);
    const sumHtml = counts.length
      ? `<div class="typecounts">${counts
          .map((c) => `<span>${esc(c.name)} <b>${c.count}</b> 次</span>`)
          .join("")}</div>
         <div class="total">累计花费 <b>¥${totalSpend(orders).toFixed(2)}</b></div>`
      : `<div class="typecounts">暂无订单</div>`;

    const monthCounts = typeCounts(monthOrders);
    // Empty month: keep the subtitle line height (nbsp) but don't repeat the
    // message — the blank detail card below carries "本月无订单".
    const msub = monthCounts.length
      ? monthCounts.map((c) => `${esc(c.name)} ${c.count} 次`).join(" · ") +
        `　¥${totalSpend(monthOrders).toFixed(2)}`
      : " ";

    const detail = monthOrders.length
      ? this._orderDetailHtml(monthOrders[oIdx], oIdx, monthOrders.length)
      : `<div class="ocard ord-empty">本月无订单</div>`;

    body.innerHTML = `
      <div class="nio-ord-loading">${this._ord.coverage === "complete" ? "已采集完整历史" : "仅已采集近期订单，统计不代表完整历史"}</div>
      <div class="nio-ord-sum">${sumHtml}</div>
      <div class="nio-ord-month">
        <button class="nav-btn mprev" ${mIdx <= minMonth ? "disabled" : ""}>‹</button>
        <div class="mlabel">${monthLabelCN(mIdx)}
          <div class="msub">${msub}</div>
        </div>
        <button class="nav-btn mnext" ${mIdx >= maxMonth ? "disabled" : ""}>›</button>
      </div>
      <div class="nio-ord-detail">${detail}</div>
    `;

    const q = (sel) => body.querySelector(sel);
    q(".mprev").addEventListener("click", () => {
      if (this._ord.monthIdx > minMonth) {
        this._ord.monthIdx--;
        this._ord.orderIdx = 0;
        this._renderOrdersPopup();
      }
    });
    q(".mnext").addEventListener("click", () => {
      if (this._ord.monthIdx < maxMonth) {
        this._ord.monthIdx++;
        this._ord.orderIdx = 0;
        this._renderOrdersPopup();
      }
    });
    const op = q(".oprev");
    const on = q(".onext");
    if (op)
      op.addEventListener("click", () => {
        if (this._ord.orderIdx > 0) {
          this._ord.orderIdx--;
          this._renderOrdersPopup();
        }
      });
    if (on)
      on.addEventListener("click", () => {
        if (this._ord.orderIdx < monthOrders.length - 1) {
          this._ord.orderIdx++;
          this._renderOrdersPopup();
        }
      });
  }

  _orderDetailHtml(o, idx, total) {
    const cat = orderStatusCat(o.orderStatusName);
    const icon = ORDER_TYPE_ICONS[o.orderType] || "mdi:receipt-text-outline";
    // One station (swaps) OR a pick-up → return pair (flexible upgrade / rental).
    let places = "";
    if (o.station) {
      places = `<div class="orow"><ha-icon icon="mdi:map-marker"></ha-icon><span>${esc(o.station)}</span></div>`;
    } else if (o.pickUpName || o.returnName) {
      if (o.pickUpName)
        places += `<div class="orow"><ha-icon icon="mdi:map-marker-up"></ha-icon><span>取&nbsp;${esc(o.pickUpName)}</span></div>`;
      if (o.returnName)
        places += `<div class="orow"><ha-icon icon="mdi:map-marker-down"></ha-icon><span>还&nbsp;${esc(o.returnName)}</span></div>`;
    }
    const fee = o.feeName ? `<div class="ofee">${esc(o.feeName)}</div>` : "";
    const ono = o.orderNo ? `<span class="ono">单号 ${esc(o.orderNo)}</span>` : "";
    return `
      <div class="onav">
        <button class="nav-btn oprev" ${idx <= 0 ? "disabled" : ""}>‹</button>
        <span>${idx + 1} / ${total} 笔</span>
        <button class="nav-btn onext" ${idx >= total - 1 ? "disabled" : ""}>›</button>
      </div>
      <div class="ocard cat-${cat}">
        <div class="ohead">
          <span class="otype"><ha-icon icon="${icon}"></ha-icon>${esc(orderTypeName(o))}</span>
          <span class="obadge cat-${cat}">${esc(o.orderStatusName || "—")}</span>
        </div>
        <div class="orow"><ha-icon icon="mdi:clock-outline"></ha-icon><span>${dateTimeCN(o.createTime)}</span></div>
        ${places}
        <div class="orow money"><span class="amt">${esc(moneyCN(o))}</span>${ono}</div>
        ${fee}
      </div>
    `;
  }

  _updateStates() {
    if (!this.shadowRoot || !this._hass || !this._entities) return;
    const hass = this._hass;
    const E = this._entities;

    const rangeEl = this.shadowRoot.getElementById("range");
    if (rangeEl && E.remaining_range && hass.states[E.remaining_range]) {
      const v = hass.states[E.remaining_range].state;
      rangeEl.textContent = isNaN(parseFloat(v)) ? "" : `- ${Math.round(v)} km`;
    }

    const setIcon = (key, icon, label, alert = false) => {
      const el = this.shadowRoot.getElementById(`ic_${key}`);
      if (!el) return;
      el.querySelector("ha-icon").setAttribute("icon", icon);
      el.querySelector(".lbl").textContent = label;
      el.classList.toggle("alert", alert);
    };
    const stateOf = (ent) => {
      const value = ent && hass.states[ent] ? hass.states[ent].state : null;
      return ["unknown", "unavailable"].includes(value) ? null : value;
    };
    if (rangeEl && !stateOf(E.remaining_range)) rangeEl.textContent = "";

    // Battery → hero badge over the car (top-right), charging-aware.
    const batt = stateOf(E.battery);
    const battEl = this.shadowRoot.getElementById("batt");
    if (battEl) {
      battEl.querySelector(".bpct").textContent = "—";
      battEl.querySelector("ha-icon").setAttribute("icon", "mdi:battery-unknown");
      battEl.classList.remove("alert");
    }
    if (battEl && batt !== null && !isNaN(parseFloat(batt))) {
      const pct = parseFloat(batt);
      const lvl = Math.max(0, Math.min(100, Math.round(pct / 10) * 10));
      const charging = stateOf(E.charging) === "on";
      const icon = charging
        ? lvl === 0
          ? "mdi:battery-charging-outline"
          : `mdi:battery-charging-${lvl}`
        : lvl >= 100
          ? "mdi:battery"
          : `mdi:battery-${lvl === 0 ? "outline" : lvl}`;
      battEl.querySelector("ha-icon").setAttribute("icon", icon);
      battEl.querySelector(".bpct").textContent = `${Math.round(pct)}%`;
      battEl.classList.toggle("alert", !charging && pct < 20);
    }

    // Consolidated motion state — canonical tri-state from the vehicle_state
    // sensor (行驶 / 驻车 / 睡眠) so the glyph always matches the detail popup's
    // primary row. Falls back to the driving+sleeping binaries if unavailable.
    const vs = stateOf(E.vehicle_state);
    const driving = stateOf(E.driving);
    const sleeping = stateOf(E.sleeping);
    const VS_ICON = {
      driving: ["mdi:steering", "行驶"],
      resting: ["mdi:sleep", "睡眠"],
      parked: ["mdi:car-brake-parking", "驻车"],
    };
    let st = VS_ICON[vs];
    if (!st && (driving !== null || sleeping !== null)) {
      if (sleeping === "on") st = ["mdi:sleep", "睡眠"];
      else if (driving === "on") st = ["mdi:steering", "行驶"];
      else if (driving === "off" && sleeping === "off") st = ["mdi:car-brake-parking", "驻车"];
    }
    if (st) setIcon("state", st[0], st[1]);
    else setIcon("state", "mdi:help-circle-outline", "未知");

    // Consolidated security — door/window open (on) or lock unlocked (on) flags
    // an alert; the label names which (门/窗/锁). All secure → shield-check.
    const door = stateOf(E.door);
    const win = stateOf(E.window);
    const lock = stateOf(E.lock);
    if (door !== null || win !== null || lock !== null) {
      const issues = [];
      if (door === "on") issues.push("门");
      if (win === "on") issues.push("窗");
      if (lock === "on") issues.push("锁");
      if (issues.length) setIcon("security", "mdi:shield-alert", issues.join("·"), true);
      else if ([door, win, lock].every((value) => value === "off")) setIcon("security", "mdi:shield-check", "安防");
      else setIcon("security", "mdi:shield-question", "未知");
    }
    else setIcon("security", "mdi:shield-question", "未知");
    // live-refresh popup values while it is open
    if (this._overlay && this._overlay.isConnected) this._renderPopupBody();
  }
}

/* -------------------------------------------------------------- editor */

class NioCarCardEditor extends HTMLElement {
  setConfig(config) {
    this._config = { ...config };
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    if (this._form) this._form.hass = hass;
  }

  _schema() {
    return [
      {
        name: "device_id",
        selector: { device: { integration: "nio" } },
      },
      { name: "name", selector: { text: {} } },
      {
        name: "bar_opacity",
        selector: { number: { min: 0, max: 100, step: 5, mode: "slider", unit_of_measurement: "%" } },
      },
      { name: "show_labels", selector: { boolean: {} } },
      { name: "bg_gradient", selector: { boolean: {} } },
      { name: "bg_image", selector: { text: {} } },
    ];
  }

  async _render() {
    if (!this.shadowRoot) this.attachShadow({ mode: "open" });
    const manifest = await fetchCarsManifest().catch(() => ({}));
    this._manifest = manifest;
    const model = this._config.model || Object.keys(manifest)[0] || "ec6";
    const colors = manifest[model]?.colors || [];

    const toHex = (arr, fallback) =>
      Array.isArray(arr)
        ? "#" + arr.map((x) => Math.max(0, Math.min(255, x)).toString(16).padStart(2, "0")).join("")
        : fallback;
    const hexBg = toHex(this._config.bg_color, "#f0f0f0");
    const hexBar = toHex(this._config.bar_color, "#000000");

    this.shadowRoot.innerHTML = `
      <style>
        .grp { margin: 12px 0 4px; font-weight: 500; }
        .colorrow { display: flex; align-items: center; gap: 10px; margin: 6px 0; font-size: 14px; }
        .colorrow span { width: 80px; }
        .colorrow input[type=color] { width: 48px; height: 28px; border: 1px solid var(--divider-color);
                                      border-radius: 6px; padding: 1px; background: none; cursor: pointer; }
        .colorrow button { border: 1px solid var(--divider-color); background: none; cursor: pointer;
                           border-radius: 12px; padding: 3px 10px; font-size: 12px;
                           color: var(--secondary-text-color); }
        .models { display: flex; flex-wrap: wrap; gap: 6px; }
        .chip { padding: 6px 14px; border-radius: 16px; cursor: pointer;
                border: 1px solid var(--divider-color); font-size: 13px; }
        .chip.sel { background: var(--primary-color); color: var(--text-primary-color, #fff);
                    border-color: var(--primary-color); }
        .swatches { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 6px; }
        .sw { width: 64px; cursor: pointer; text-align: center; }
        .sw img { width: 64px; height: 40px; object-fit: cover; border-radius: 6px;
                  border: 2px solid transparent; display: block; background: #f3f3f3; }
        .sw.sel img { border-color: var(--primary-color); }
        .sw .nm { font-size: 10px; color: var(--secondary-text-color);
                  white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
      </style>
      <div id="form"></div>
      <div class="grp">颜色</div>
      <div class="colorrow"><span>背景颜色</span>
        <input type="color" id="bgc" value="${hexBg}"><button id="bgc_clr">恢复默认</button></div>
      <div class="colorrow"><span>底栏颜色</span>
        <input type="color" id="barc" value="${hexBar}"><button id="barc_clr">恢复默认</button></div>
      <div class="grp">车型</div>
      <div class="models">
        ${Object.entries(manifest)
          .map(
            ([slug, m]) =>
              `<div class="chip ${slug === model ? "sel" : ""}" data-model="${slug}">${m.name}</div>`
          )
          .join("")}
      </div>
      <div class="grp">车身颜色</div>
      <div class="swatches">
        ${colors
          .map((c) => {
            const img = (c.thumb ? `${STATIC_BASE}/cars/${c.thumb}` : `${STATIC_BASE}/cars/${c.file}`) + `?a=${ASSET_VER}`;
            const sel = c.slug === (this._config.color || "");
            return `<div class="sw ${sel ? "sel" : ""}" data-color="${c.slug}" title="${c.zh || c.slug}">
                      <img src="${img}" loading="lazy"><div class="nm">${c.zh || c.slug}</div>
                    </div>`;
          })
          .join("")}
      </div>
    `;

    const form = document.createElement("ha-form");
    form.hass = this._hass;
    form.data = { bar_opacity: 40, show_labels: true, bg_gradient: true, ...this._config };
    form.schema = this._schema();
    form.computeLabel = (s) =>
      ({
        device_id: "车辆（NIO 设备）",
        name: "显示名称（可选）",
        bg_color: "背景颜色",
        bar_color: "底栏颜色",
        bar_opacity: "底栏不透明度",
        show_labels: "图标下方显示状态文字",
        bg_gradient: "背景渐变质感（左上亮 → 右下暗）",
        bg_image: "背景图片 URL（可选，盖过背景颜色）",
      }[s.name] || s.name);
    form.addEventListener("value-changed", (ev) => {
      this._config = { ...this._config, ...ev.detail.value };
      this._emit();
    });
    this.shadowRoot.getElementById("form").appendChild(form);
    this._form = form;

    const hexToRgb = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
    const wireColor = (inputId, clearId, key) => {
      this.shadowRoot.getElementById(inputId).addEventListener("change", (ev) => {
        this._config = { ...this._config, [key]: hexToRgb(ev.target.value) };
        this._emit();
      });
      this.shadowRoot.getElementById(clearId).addEventListener("click", () => {
        const next = { ...this._config };
        delete next[key];
        this._config = next;
        this._emit();
        this._render();
      });
    };
    wireColor("bgc", "bgc_clr", "bg_color");
    wireColor("barc", "barc_clr", "bar_color");

    this.shadowRoot.querySelectorAll(".chip").forEach((el) =>
      el.addEventListener("click", () => {
        const m = el.dataset.model;
        const first = this._manifest[m]?.colors?.[0]?.slug || "cloud_white";
        this._config = { ...this._config, model: m, color: first };
        this._emit();
        this._render();
      })
    );
    this.shadowRoot.querySelectorAll(".sw").forEach((el) =>
      el.addEventListener("click", () => {
        this._config = { ...this._config, color: el.dataset.color };
        this._emit();
        this._render();
      })
    );
  }

  _emit() {
    const config = { type: "custom:nio-car-card", ...this._config };
    fireEvent(this, "config-changed", { config });
  }
}

// double-load safe: a second import (e.g. cache-buster URL change) must not
// throw "name already registered" — that rejection wedges HA's card picker
if (!customElements.get("nio-car-card")) {
  customElements.define("nio-car-card", NioCarCard);
}
if (!customElements.get("nio-car-card-editor")) {
  customElements.define("nio-car-card-editor", NioCarCardEditor);
}

const PANORAMA_GROUPS = [
  { title: "电池与续航", icon: "mdi:battery-high", sample: "soc_sample_time", rows: [
    ["battery", "电池电量"], ["remaining_actual_range", "实际续航"],
    ["remaining_range", "CLTC 续航"], ["range_achievement_rate", "续航达成率"],
  ] },
  { title: "充电状态", icon: "mdi:ev-station", sample: "soc_sample_time", rows: [
    ["charging", "充电状态"], ["charging_power", "充电功率"],
    ["charging_current", "充电电流"], ["charging_voltage", "充电电压"],
    ["charging_limit", "限充目标"],
  ] },
  { title: "门窗与座舱", icon: "mdi:car-door", sample: "door_sample_time", rows: [
    ["lock", "车锁"], ["door", "车门与舱盖"], ["window", "车窗"],
    ["inside_temperature", "车内温度"], ["outside_temperature", "车外温度"],
  ], extra: [
    ["door_ajar_front_left_status", "左前门"], ["door_ajar_front_right_status", "右前门"],
    ["door_ajar_rear_left_status", "左后门"], ["door_ajar_rear_right_status", "右后门"],
    ["engine_hood_ajar_status", "机舱盖"], ["tailgate_ajar_status", "尾门"],
    ["seat_heat_front_left", "左前座椅加热档位"], ["seat_heat_front_right", "右前座椅加热档位"],
    ["seat_heat_rear_left", "左后座椅加热档位"], ["seat_heat_rear_right", "右后座椅加热档位"],
    ["steering_wheel_heat", "方向盘加热状态"],
    ["seat_vent_front_left", "左前座椅通风档位"], ["seat_vent_front_right", "右前座椅通风档位"],
    ["seat_vent_rear_left", "左后座椅通风档位"], ["seat_vent_rear_right", "右后座椅通风档位"],
    ["battery_preheat_state", "电池预热状态代码"], ["battery_warmup_state", "电池保温状态代码"],
    ["air_conditioner_state", "空调状态代码"],
    ["window_position_front_left", "左前窗开度"], ["window_position_front_right", "右前窗开度"],
    ["window_position_rear_left", "左后窗开度"], ["window_position_rear_right", "右后窗开度"],
    ["sunroof_position", "天窗开度"], ["second_charge_port_ajar_status", "充电口"],
    ["hvac_sample_time", "温度采样"],
    ["window_sample_time", "车窗采样"], ["heating_sample_time", "舒适采样"],
    ["mirror_front_left", "左后视镜代码"], ["mirror_front_right", "右后视镜代码"],
    ["sunroof_shade_position", "天窗遮阳帘位置"], ["cabin_pm25", "PM2.5原始值"],
    ["cabin_filter_active", "空气过滤状态"], ["overheat_protection_state", "过热保护代码"], ["defrost_state", "除霜代码"],
  ] },
  { title: "四轮轮胎", icon: "mdi:car-tire-alert", sample: "tyre_sample_time", tyres: true },
  { title: "车辆信息", icon: "mdi:car-info", sample: "exterior_sample_time", rows: [
    ["vehicle_state", "车辆状态"], ["mileage", "总里程"],
    ["fota_version", "系统版本"], ["location", "停车位置"],
  ], extra: [["driving_mode", "驾驶模式代码"], ["remote_park_mode", "远程泊车模式代码"],
    ["gear", "挡位代码"], ["speed", "车速原始值"], ["parking_active_feature", "泊车功能代码"]] },
  { title: "同步与采样", icon: "mdi:cloud-sync-outline", rows: [
    ["last_fetch_time", "HA 获取时间"], ["soc_sample_time", "电池采样"],
    ["tyre_sample_time", "轮胎采样"], ["cdc_connected", "CDC 连接"],
    ["adc_connected", "ADC 连接"], ["response_time", "请求耗时"],
    ["access_token_expiry", "Access 标称到期"], ["refresh_token_expiry", "Refresh 标称到期"],
  ], note: "车辆休眠时采样可能较旧；获取成功不等于重新采样。" },
];

class NioPanoramaCard extends HTMLElement {
  static getConfigElement() {
    const editor = document.createElement("nio-car-card-editor");
    editor.addEventListener("config-changed", (event) => {
      event.detail.config.type = "custom:nio-panorama-card";
    });
    return editor;
  }

  static getStubConfig() { return NioCarCard.getStubConfig(); }
  getCardSize() { return 15; }
  getLayoutOptions() { return { grid_rows: "auto", grid_columns: "full" }; }

  setConfig(config) {
    this._config = config || {};
    this._entities = null;
    this._resolving = false;
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    const deviceId = this._config?.device_id;
    if (deviceId && !this._entities && !this._resolving) {
      this._resolving = true;
      resolveDeviceEntities(hass, deviceId).then((map) => {
        if (deviceId !== this._config.device_id) return;
        this._entities = map;
        this._update();
      }).catch(() => { this._resolving = false; });
    }
    if (this._hero) this._hero.hass = hass;
    if (this._mapCard) this._mapCard.hass = hass;
    this._update();
  }

  _reading([key, label]) {
    return `<button class="reading" data-key="${key}" disabled>
      <span class="label">${label}</span><span class="value">—</span></button>`;
  }

  _render() {
    if (!this.shadowRoot) this.attachShadow({ mode: "open" });
    const tyres = [
      ["front_left", "左前轮"], ["front_right", "右前轮"],
      ["rear_left", "左后轮"], ["rear_right", "右后轮"],
    ];
    this.shadowRoot.innerHTML = `
      <style>
        :host { display:block; container-type:inline-size; --nio-accent:#246fba;
          --nio-line:var(--divider-color,#e2e6ec); --nio-muted:var(--secondary-text-color,#606873);
          color:var(--primary-text-color,#202731); font-family:var(--paper-font-body1_-_font-family,inherit); }
        :host([dark]) { --nio-accent:#349dbf; }
        * { box-sizing:border-box; }
        .heading { display:flex; align-items:center; gap:12px; margin:0 2px 16px; }
        .eyebrow { color:var(--nio-accent); font-size:11px; font-weight:700; letter-spacing:2px; }
        h1 { margin:4px 0 0; font-size:24px; font-weight:650; }
        .state { margin-left:auto; padding:7px 12px; border:1px solid var(--nio-line);
          border-radius:20px; font-size:13px; white-space:nowrap; }
        .top { display:grid; grid-template-columns:1.25fr 1fr; gap:16px; align-items:center; }
        nio-car-card { display:block; min-width:0; }
        .stats { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:12px; }
        ha-card { border:1px solid var(--nio-line); box-shadow:none; border-radius:16px;
          background:var(--ha-card-background,var(--card-background-color,#fff)); overflow:hidden; }
        .stat { padding:20px 18px; min-width:0; }
        .stat:first-child { grid-column:1/-1; }
        .stat .label { display:block; color:var(--nio-muted); font-size:13px; }
        .stat .value { display:block; font-size:27px; color:var(--nio-accent); font-weight:650;
          margin-top:8px; font-variant-numeric:tabular-nums; overflow-wrap:anywhere; }
        .stat:first-child .value { font-size:38px; }
        .stat .unit { font-size:13px; font-weight:500; margin-left:3px; }
        .source { color:var(--nio-muted); font-size:11px; margin-top:8px; }
        .panels { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:16px; margin-top:20px; }
        .panel { padding:16px; min-width:0; align-self:start; }
        h2 { display:flex; align-items:center; gap:9px; margin:0 0 12px; font-size:16px; font-weight:600; }
        h2 ha-icon { color:var(--nio-accent); --mdc-icon-size:21px; }
        .reading { display:flex; justify-content:space-between; align-items:center; width:100%; gap:12px;
          min-height:44px; padding:9px 0; border:0; border-bottom:1px solid var(--nio-line);
          background:none; color:inherit; font:inherit; text-align:left; cursor:pointer; }
        .reading:disabled { cursor:default; opacity:1; }
        .reading .label { color:var(--nio-muted); font-size:13px; flex-shrink:0; }
        .reading .value { text-align:right; font-size:14px; font-weight:550;
          font-variant-numeric:tabular-nums; overflow-wrap:anywhere; }
        button:focus-visible,summary:focus-visible { outline:2px solid var(--nio-accent); outline-offset:3px; border-radius:4px; }
        button:not(:disabled):hover { background:var(--secondary-background-color,#f4f6f8); }
        .sample,.note { font-size:11px; color:var(--nio-muted); line-height:1.7; margin-top:12px; }
        .tyres { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:12px; }
        .tyre { border:1px solid var(--nio-line); border-radius:12px; padding:10px; min-width:0; }
        .tyre h3 { margin:0 0 3px; font-size:12px; color:var(--nio-muted); font-weight:500; }
        .tyre .reading { flex-direction:column; align-items:flex-start; gap:3px; padding:7px 0; }
        .tyre .reading .value { font-size:18px; text-align:left; }
        .tyre .reading .label { font-size:10px; }
        details { margin-top:14px; }
        summary { cursor:pointer; color:var(--nio-accent); font-size:12px; padding:8px 0; }
        .footer { display:flex; justify-content:space-between; gap:16px; margin:16px 2px 0;
          color:var(--nio-muted); font-size:11px; line-height:1.7; }
        .footer a { color:var(--nio-accent); white-space:nowrap; }
        .chips { display:flex; flex-wrap:wrap; gap:8px; margin:0 2px 16px; }
        .chip { display:inline-flex; align-items:center; gap:6px; padding:6px 12px; border-radius:20px;
          border:1px solid var(--nio-line); font-size:12.5px; background:var(--ha-card-background,var(--card-background-color,#fff)); }
        .chip ha-icon { --mdc-icon-size:16px; color:var(--nio-muted); }
        .chip .chip-val { font-weight:600; font-variant-numeric:tabular-nums; }
        .chip[data-tone="ok"] { border-color:color-mix(in srgb,#2e9e6b 45%,var(--nio-line)); }
        .chip[data-tone="ok"] ha-icon,.chip[data-tone="ok"] .chip-val { color:#2e9e6b; }
        .chip[data-tone="warn"] { border-color:color-mix(in srgb,#d9822b 55%,var(--nio-line)); }
        .chip[data-tone="warn"] ha-icon,.chip[data-tone="warn"] .chip-val { color:#d9822b; }
        .chip[data-tone="bad"] { border-color:color-mix(in srgb,#d64545 55%,var(--nio-line)); }
        .chip[data-tone="bad"] ha-icon,.chip[data-tone="bad"] .chip-val { color:#d64545; }
        .actions { display:grid; grid-template-columns:repeat(6,minmax(0,1fr)); gap:10px; margin:0 2px 18px; }
        .action-btn { display:flex; flex-direction:column; align-items:center; gap:7px; padding:14px 6px;
          border:1px solid var(--nio-line); border-radius:14px; background:var(--ha-card-background,var(--card-background-color,#fff));
          color:inherit; font:inherit; font-size:12.5px; cursor:pointer; transition:transform .08s ease,border-color .15s ease; }
        .action-btn ha-icon { --mdc-icon-size:24px; color:var(--nio-accent); }
        .action-btn:not(:disabled):hover { border-color:var(--nio-accent); }
        .action-btn:not(:disabled):active { transform:scale(.96); }
        .action-btn:disabled { opacity:.45; cursor:not-allowed; }
        .action-btn[data-action="lock"] ha-icon { color:#2e9e6b; }
        .action-btn[data-action="unlock"] ha-icon, .action-btn[data-action="unlock_start"] ha-icon { color:#d9822b; }
        .actions-note { grid-column:1/-1; font-size:11px; color:var(--nio-muted); margin-top:-4px; }
        .confirm-overlay { position:fixed; inset:0; z-index:99; display:flex; align-items:center; justify-content:center;
          background:rgba(0,0,0,.45); padding:20px; }
        .confirm-box { width:min(420px,100%); border-radius:18px; padding:24px;
          background:var(--ha-card-background,var(--card-background-color,#fff)); color:var(--primary-text-color,#202731);
          box-shadow:0 12px 40px rgba(0,0,0,.3); }
        .confirm-box h3 { margin:0 0 10px; font-size:18px; display:flex; align-items:center; gap:9px; }
        .confirm-box h3 ha-icon { color:var(--nio-accent); --mdc-icon-size:24px; }
        .confirm-box p { margin:0 0 16px; font-size:13.5px; color:var(--nio-muted); line-height:1.6; }
        .confirm-box .temp-row { display:flex; align-items:center; gap:12px; margin:0 0 18px; font-size:14px; }
        .confirm-box .pin-row { display:flex; align-items:center; gap:12px; margin:0 0 18px; font-size:14px; }
        .confirm-box .pin-row input { flex:1; padding:9px 12px; border:1px solid var(--nio-line); border-radius:9px;
          background:var(--ha-card-background,var(--card-background-color,#fff)); color:inherit; font:inherit; letter-spacing:4px; }
        .confirm-box .pin-hint { color:#d64545; font-size:12px; min-width:96px; }
        .confirm-box input[type="range"] { flex:1; accent-color:var(--nio-accent); }
        .confirm-box .temp-val { font-weight:650; min-width:48px; text-align:right; font-variant-numeric:tabular-nums; }
        .confirm-btns { display:flex; gap:10px; justify-content:flex-end; }
        .confirm-btns button { padding:10px 20px; border-radius:10px; border:1px solid var(--nio-line);
          background:none; color:inherit; font:inherit; font-size:14px; cursor:pointer; }
        .confirm-btns button.primary { background:var(--nio-accent); border-color:var(--nio-accent); color:#fff; font-weight:600; }
        .confirm-btns button:disabled { opacity:.5; cursor:wait; }
        .nio-toast { position:fixed; left:50%; bottom:28px; transform:translateX(-50%); z-index:100;
          padding:12px 22px; border-radius:12px; font-size:13.5px; color:#fff; background:#2e9e6b;
          box-shadow:0 6px 24px rgba(0,0,0,.25); max-width:90vw; text-align:center; }
        .nio-toast[data-tone="bad"] { background:#d64545; }
        .nio-toast[data-tone="warn"] { background:#d9822b; }
        @container (max-width:850px) { .panels { grid-template-columns:repeat(2,minmax(0,1fr)); } }
        @container (max-width:520px) {
          .top,.panels { grid-template-columns:1fr; }
          .actions { grid-template-columns:repeat(3,minmax(0,1fr)); gap:8px; }
          .action-btn { padding:12px 4px; font-size:12px; }
          .stats { grid-template-columns:repeat(3,minmax(0,1fr)); gap:8px; }
          .stat { padding:14px 10px; } .stat:first-child { grid-column:auto; }
          .stat .value,.stat:first-child .value { font-size:20px; white-space:nowrap; }
          .stat .unit { font-size:11px; }
          .source { font-size:10px; } h1 { font-size:22px; }
          .panels { gap:12px; margin-top:16px; }
          .footer { flex-direction:column; gap:6px; }
        }
      </style>
      <header class="heading"><div><div class="eyebrow">NIO · VEHICLE OVERVIEW</div>
        <h1>${esc(this._config.name || "我的 EC6")}</h1></div><span class="state" id="vehicle-state">—</span></header>
      <div class="chips" id="status-chips">
        ${[["lock","mdi:car-key","锁态"],["door","mdi:car-door","车门"],["window","mdi:car-window","车窗"],
           ["charging","mdi:ev-plug-type2","充电"],["tyre_pressure_alert","mdi:car-tire-alert","胎压"],["air_conditioner_state","mdi:air-conditioner","空调"]]
          .map(([key,icon,label]) => `<span class="chip" data-chip="${key}"><ha-icon icon="${icon}"></ha-icon>${label}<span class="chip-val">—</span></span>`).join("")}
      </div>
      <div class="actions" id="quick-actions">
        ${[["lock","mdi:lock","锁车"],["unlock_start","mdi:lock-open-variant","解锁并启动"],["findme","mdi:car-connected","寻车"],
           ["climate_on","mdi:air-conditioner","开空调"],["climate_off","mdi:air-filter","关空调"],["checkin","mdi:calendar-check","签到"]]
          .map(([action,icon,label]) => `<button class="action-btn" data-action="${action}"><ha-icon icon="${icon}"></ha-icon>${label}</button>`).join("")}
        <div class="actions-note" id="actions-note">车控需在集成选项中启用，且每次操作都会二次确认。</div>
      </div>
      <div class="top"><nio-car-card></nio-car-card><div class="stats">
        ${[["battery", "电池电量"], ["remaining_actual_range", "实际续航"], ["remaining_range", "CLTC 续航"]].map(
          ([key, label]) => `<ha-card class="stat"><span class="label">${label}</span>
            <span class="value" data-stat="${key}">—</span><div class="source">最近车辆采样</div></ha-card>`
        ).join("")}
      </div></div>
      <div class="panels">${PANORAMA_GROUPS.map((group) => `
        <ha-card class="panel"><h2><ha-icon icon="${group.icon}"></ha-icon>${group.title}</h2>
          ${group.tyres ? `<div class="tyres">${tyres.map(([corner, label]) => `
            <div class="tyre"><h3>${label}</h3>${this._reading([`tyre_pressure_${corner}`, "胎压"])}
              ${this._reading([`tyre_temperature_${corner}`, "胎温"])}</div>`).join("")}</div>`
            : group.rows.map((row) => this._reading(row)).join("")}
          ${group.extra ? `<details><summary>展开详细状态</summary>${group.extra.map((row) => this._reading(row)).join("")}</details>` : ""}
          ${group.sample ? `<div class="sample">采样时间 · <span data-time="${group.sample}">—</span></div>` : ""}
          ${group.note ? `<div class="note">${group.note}</div>` : ""}
        </ha-card>`).join("")}</div>
      <ha-card class="panel" style="margin-top:16px"><h2><ha-icon icon="mdi:receipt-text-outline"></ha-icon>服务与换电记录</h2>
        ${[["order_total", "已采集订单"], ["orders_coverage", "覆盖范围"], ["orders_last_sync", "最近同步"],
          ["swap_count", "已采集换电次数"], ["swap_total_cost", "已采集换电费用"],
          ["swap_top_station", "已记录常用换电站"], ["orders_backfill_stalled", "回填停滞"]].map((row) => this._reading(row)).join("")}
        <button class="reading" id="service-records" disabled><span class="label">查看近期账单</span><span class="value">详情</span></button>
        <div class="note">独立低频同步 · 范围以“覆盖范围”为准；近期记录不代表完整历史。</div>
      </ha-card>
      <ha-card class="panel" style="margin-top:16px"><h2><ha-icon icon="mdi:chart-timeline-variant"></ha-icon>行程与能耗分析</h2>
        ${[["observed_daily_distance", "今日已观测里程"], ["latest_journey_distance", "最近行程里程"],
          ["journey_count", "已保存行程"], ["measured_consumption", "SOC 差值计算电耗"],
          ["consumption_segment_count", "有效电耗段"], ["predicted_consumption", "实验性预测电耗"],
          ["model_sample_count", "训练样本"], ["model_training_error", "训练误差"], ["model_status", "模型状态"],
          ["model_validation_count", "留出验证样本"], ["model_validation_mae", "留出MAE"],
          ["model_empirical_90_error", "经验90%误差"], ["model_validation_status", "校准状态"]]
          .map((row) => this._reading(row)).join("")}
        <button class="reading" id="history-details"><span class="label">查看历史与最近行程</span><span class="value">详情</span></button>
        <div id="history-body" class="note" hidden></div>
        <div class="note">里程仅覆盖 HA 已观测时段；电耗由 SOC 差值与配置容量计算，非官方能耗。排除充换电、过期与断档。预测仅在训练范围内显示，训练误差不是置信区间。</div>
      </ha-card>
      <ha-card class="panel" style="margin-top:16px"><h2><ha-icon icon="mdi:calendar-check"></ha-icon>每日签到</h2>
        ${[["checked_in_today", "今日签到"], ["continuous_days", "连续天数"], ["checkin_credit", "签到积分"],
          ["checkin_status", "状态"], ["checkin_attempt_day", "尝试日期"]].map((row) => this._reading(row)).join("")}
        <div class="note">启用后09:00起每日最多一次；失败当天不自动重试。状态以官方返回为准。</div>
      </ha-card>
      <ha-card class="panel" style="margin-top:16px"><h2><ha-icon icon="mdi:map-marker-path"></ha-icon>停车位置与已记录轨迹</h2>
        <button class="reading" id="show-map"><span class="label">显示 HA 24 小时地图</span><span class="value">查看</span></button>
        <div id="history-map" hidden></div>
        <div class="note">轨迹来自 HA Recorder 已记录的位置；不是官方完整行程。地图由 HA 提供，遵循 HA 地图服务配置。</div>
      </ha-card>
      <ha-card class="panel" style="margin-top:16px"><h2><ha-icon icon="mdi:shield-car"></ha-icon>离车生态与灯光</h2>
        ${[["pet_mode", "宠物模式代码"], ["camping_mode", "露营模式代码"], ["power_hold_mode", "离车不下电代码"],
          ["defender_mode", "守卫模式代码"], ["remote_video_state", "远程查看代码"], ["child_presence_state", "儿童遗留检测代码"],
          ["head_light_state", "前大灯状态代码"], ["day_running_light_state", "日行灯状态代码"],
          ["low_voltage_battery_soc", "12V 电量"], ["low_voltage_battery_voltage", "12V 电压"], ["fridge_temperature", "冰箱温度"]]
          .map((row) => this._reading(row)).join("")}
        <div class="note">保留官方状态代码；“—”表示车型未返回或未知，不将缺失值视为关闭。未返回的 12V / 冰箱 / 储物箱状态不补造数据。</div>
      </ha-card>
      <ha-card class="panel" style="margin-top:16px"><h2><ha-icon icon="mdi:wrench-clock"></ha-icon>维保状态</h2>
        ${[["maintenance_state", "官方状态代码"], ["maintenance_item_count", "当前维保项目"]].map((row) => this._reading(row)).join("")}
        <div class="note">当前状态来自 RVS；空列表不代表已获得完整维保历史。</div>
      </ha-card>
      <footer class="footer"><span>共用 HA 车况快照 · 驾驶 / 白天 / 夜间默认 5 / 15 / 30 分钟<br>
        “—” 表示未知、不可用或车型未返回；点击读数查看实体详情。</span>
        <a href="/config/integrations/integration/nio">集成与重新认证</a></footer>`;
    this.shadowRoot.getElementById("show-map").addEventListener("click", async () => {
      const map = this.shadowRoot.getElementById("history-map");
      if (!map.hidden) { map.hidden = true; return; }
      map.hidden = false;
      if (!this._entities?.location) { map.textContent = "没有可用的位置实体。"; return; }
      try {
        const helpers = await window.loadCardHelpers();
        const card = helpers.createCardElement({type:"map", entities:[this._entities.location], hours_to_show:24});
        card.hass = this._hass;
        this._mapCard = card;
        map.replaceChildren(card);
      } catch { map.textContent = "HA 地图组件未能加载。"; }
    });
    this.shadowRoot.getElementById("history-details").addEventListener("click", () => this._loadHistory());
    this.shadowRoot.getElementById("service-records").addEventListener("click", () => this._hero._openOrdersPopup());
    this._hero = this.shadowRoot.querySelector("nio-car-card");
    this._hero.setConfig({ ...this._config, type: "custom:nio-car-card", show_orders:false });
    if (this._hass) this._hero.hass = this._hass;
    this.shadowRoot.querySelectorAll("button[data-key]").forEach((button) => {
      button.addEventListener("click", () => {
        const entityId = this._entities?.[button.dataset.key];
        if (entityId) fireEvent(this, "hass-more-info", { entityId });
      });
    });
    this.shadowRoot.querySelectorAll(".action-btn").forEach((button) => {
      button.addEventListener("click", () => this._confirmControl(button.dataset.action));
    });
    this._update();
  }

  _controlMeta(action) {
    return {
      lock: { title: "锁车", icon: "mdi:lock", warn: "将远程锁定全部车门。请确认车辆已停稳、车内无人需要离开。" },
      unlock: { title: "解锁", icon: "mdi:lock-open-variant", warn: "将远程解锁全部车门。请确认车辆停在安全位置，解锁后车辆可被他人打开。解锁需输入 6 位服务 PIN。", pin: true },
      unlock_start: { title: "解锁并启动", icon: "mdi:lock-open-variant", warn: "将解锁全部车门并启动车辆（远程解锁并启动）。请确认车辆停在安全位置；2 分钟内未踩制动踏板并挂挡会自动退出远程启动。需输入 6 位服务 PIN。", pin: true },
      findme: { title: "寻车", icon: "mdi:car-connected", warn: "车辆将闪灯鸣笛以便定位。请确认不会在安静场所扰民。" },
      climate_on: { title: "开空调", icon: "mdi:air-conditioner", warn: "将远程启动空调并设定温度。车辆需处于驻车状态。", temp: true },
      climate_off: { title: "关空调", icon: "mdi:air-filter", warn: "将远程关闭空调。" },
      checkin: { title: "每日签到", icon: "mdi:calendar-check", warn: "向官方发起今日签到（每日最多一次，失败当天不重试）。" },
    }[action];
  }

  _confirmControl(action) {
    if (READ_ONLY_MODE || !ENABLED_CONTROL_ACTIONS.has(action) || (action === "checkin" && !CHECKIN_ENABLED)) return;
    const meta = this._controlMeta(action);
    if (!meta || !this._hass) return;
    const overlay = document.createElement("div");
    overlay.className = "confirm-overlay";
    overlay.innerHTML = `<div class="confirm-box" role="dialog" aria-modal="true">
      <h3><ha-icon icon="${meta.icon}"></ha-icon>${meta.title}</h3>
      <p>${meta.warn}</p>
      ${meta.temp ? `<div class="temp-row">温度<input type="range" min="18" max="30" step="0.5" value="22"><span class="temp-val">22°C</span></div>` : ""}
      ${meta.pin ? `<div class="pin-row">服务 PIN<input type="password" inputmode="numeric" maxlength="6" autocomplete="off" placeholder="6 位数字"><span class="pin-hint"></span></div>` : ""}
      <div class="confirm-btns"><button class="cancel">取消</button><button class="primary">确认${meta.title}</button></div>
    </div>`;
    this.shadowRoot.appendChild(overlay);
    const range = overlay.querySelector("input[type=range]");
    const tempVal = overlay.querySelector(".temp-val");
    if (range) range.addEventListener("input", () => { tempVal.textContent = `${range.value}°C`; });
    const pinInput = overlay.querySelector("input[type=password]");
    const pinHint = overlay.querySelector(".pin-hint");
    const close = () => overlay.remove();
    overlay.addEventListener("click", (e) => { if (e.target === overlay) close(); });
    overlay.querySelector(".cancel").addEventListener("click", close);
    overlay.querySelector(".primary").addEventListener("click", async () => {
      const pin = pinInput ? pinInput.value.trim() : undefined;
      if (pinInput && !/^[0-9]{6}$/.test(pin)) { if (pinHint) pinHint.textContent = "请输入 6 位数字 PIN"; pinInput.focus(); return; }
      const btn = overlay.querySelector(".primary");
      btn.disabled = true; btn.textContent = "发送中…";
      const temperature = range ? parseFloat(range.value) : undefined;
      await this._sendControl(action, temperature, pin, close);
    });
  }

  async _sendControl(action, temperature, pin, close) {
    try {
      let result;
      if (action === "checkin") {
        result = await this._hass.callService("nio", "checkin", { device_id: this._config.device_id }, undefined, false, true);
        const r = result?.response || {};
        this._toast(r.checked_in_today ? "签到成功" : `签到未确认：${r.checkin_status || "见集成状态"}`, r.checked_in_today ? "ok" : "warn");
      } else {
        const data = { device_id: this._config.device_id, action, confirm: true };
        if (temperature != null) data.temperature = temperature;
        if (pin) data.pin = pin;
        result = await this._hass.callService("nio", "vehicle_control", data, undefined, false, true);
        const r = result?.response || {};
        const ok = ["accepted", "succeeded"].includes(r.status);
        this._toast(ok ? `${this._controlMeta(action).title}指令已下发${r.vehicle_status === "running" ? "（车辆执行中）" : ""}` : `指令未通过：${r.message || r.status || "未知"}`, ok ? "ok" : "bad");
      }
      close();
    } catch (error) {
      this._toast(`操作失败：${error?.message || error}`, "bad");
      const btn = this.shadowRoot.querySelector(".confirm-overlay .primary");
      if (btn) { btn.disabled = false; btn.textContent = "重试"; }
    }
  }

  _toast(message, tone) {
    this.shadowRoot.querySelectorAll(".nio-toast").forEach((n) => n.remove());
    const toast = document.createElement("div");
    toast.className = "nio-toast";
    toast.dataset.tone = tone || "ok";
    toast.textContent = message;
    this.shadowRoot.appendChild(toast);
    setTimeout(() => toast.remove(), 4200);
  }

  async _loadHistory() {
    const body = this.shadowRoot.getElementById("history-body");
    if (!body.hidden) { body.hidden = true; return; }
    body.hidden = false;
    body.textContent = "读取 HA 历史快照…";
    try {
      const result = await this._hass.callService("nio", "get_vehicle_history",
        {device_id:this._config.device_id}, undefined, false, true);
      const data = result.response;
      body.replaceChildren();
      const note = document.createElement("p");
      note.textContent = `保存 ${data.points.length} 个遥测样本、${data.journeys.length} 个行程。${data.battery_capacity_kwh ? `配置容量 ${data.battery_capacity_kwh} kWh。` : "未配置容量，不计算电耗。"}`;
      body.appendChild(note);
      if (data.daily?.length) {
        const table = document.createElement("table");
        table.style.width = "100%";
        const header = document.createElement("tr");
        for (const label of ["日期", "已观测里程 km", "计算能耗 kWh", "样本"]) {
          const cell = document.createElement("th"); cell.textContent = label; header.appendChild(cell);
        }
        table.appendChild(header);
        for (const day of data.daily.slice(-30).reverse()) {
          const row = document.createElement("tr");
          for (const value of [day.date, day.distance_km, day.energy_kwh, day.samples]) {
            const cell = document.createElement("td"); cell.textContent = value == null ? "—" : String(value); row.appendChild(cell);
          }
          table.appendChild(row);
        }
        body.appendChild(table);
      }
      for (const journey of data.journeys.slice(-20).reverse()) {
        const row = document.createElement("p");
        const date = new Intl.DateTimeFormat("zh-CN", {timeZone:this._hass.config.time_zone, dateStyle:"short",timeStyle:"short"});
        row.textContent = `${date.format(new Date(journey.start_time * 1000))} → ${date.format(new Date(journey.end_time * 1000))} · ${journey.distance_km} km · ${Math.round(journey.duration_minutes)} 分钟`;
        body.appendChild(row);
      }
      if (!data.journeys.length) {
        const empty = document.createElement("p");
        empty.textContent = data.journeys_enabled ? "等待下一次小时级行程采集。" : "行程查询未启用；可在集成历史选项中开启。";
        body.appendChild(empty);
      }
    } catch {
      body.textContent = "历史快照读取失败，请检查 HA 集成是否已加载。";
    }
  }

  _value(key) {
    const id = this._entities?.[key];
    const state = this._hass?.states[id];
    if (!state || ["unknown", "unavailable"].includes(state.state)) return "—";
    if (key.endsWith("_time") || key.endsWith("_expiry") || key === "orders_last_sync") {
      const time = Date.parse(state.state);
      if (!Number.isFinite(time)) return "—";
      return new Intl.DateTimeFormat("zh-CN", {
        ...(key.endsWith("_expiry") ? {year:"numeric"} : {}),
        month:"2-digit", day:"2-digit", hour:"2-digit", minute:"2-digit", hour12:false,
        timeZone:this._hass.config.time_zone,
      }).format(new Date(time));
    }
    if (key === "vehicle_state") return { driving:"行驶", parked:"驻车", resting:"休眠" }[state.state] || "—";
    if (id.startsWith("binary_sensor.") && ["on", "off"].includes(state.state)) {
      const labels = key === "lock" ? ["未锁", "已锁"]
        : key === "charging" ? ["充电中", "未充电"]
        : key.endsWith("connected") ? ["已连接", "未连接"] : ["开启", "关闭"];
      return labels[state.state === "on" ? 0 : 1];
    }
    if (key === "location") return {home:"在家", not_home:"离家"}[state.state] || state.state;
    if (key === "orders_coverage") return {recent:"近期记录", complete:"完整历史"}[state.state] || "—";
    if (key === "model_status") return {collecting:"积累有效样本", experimental:"实验模型"}[state.state] || "—";
    if (key === "model_validation_status") return {insufficient_samples:"样本不足", outside_training_range:"验证超出训练范围", chronological_holdout:"时间留出验证"}[state.state] || "—";
    if (key === "checkin_status") return {confirmed:"官方确认", failed:"当日未重试", unknown:"未确认"}[state.state] || "—";
    if (["checked_in_today", "orders_backfill_stalled"].includes(key)) return {True:"是", False:"否", true:"是", false:"否"}[state.state] || "—";
    return formatState(this._hass, id);
  }

  _update() {
    if (!this.shadowRoot || !this._hass) return;
    this.toggleAttribute("dark", !!this._hass.themes?.darkMode);
    this.shadowRoot.querySelectorAll("button[data-key]").forEach((button) => {
      const key = button.dataset.key;
      button.disabled = !this._entities?.[key];
      button.querySelector(".value").textContent = this._value(key);
    });
    this.shadowRoot.querySelectorAll("[data-stat]").forEach((node) => {
      const value = this._value(node.dataset.stat).replace(/[\u00a0\u202f]/g, " ");
      const unit = this._hass.states[this._entities?.[node.dataset.stat]]?.attributes.unit_of_measurement;
      if (unit && value.endsWith(` ${unit}`)) {
        const label = document.createElement("span");
        label.className = "unit";
        label.textContent = unit;
        node.replaceChildren(document.createTextNode(value.slice(0, -unit.length - 1)), label);
      } else node.textContent = value;
    });
    this.shadowRoot.querySelectorAll("[data-time]").forEach((node) => {
      node.textContent = this._value(node.dataset.time);
    });
    const chipDefs = {
      lock: { on: "未锁", off: "已锁", onTone: "bad", offTone: "ok" },
      door: { on: "未关", off: "全关", onTone: "warn", offTone: "ok" },
      window: { on: "未关", off: "全关", onTone: "warn", offTone: "ok" },
      charging: { on: "充电中", off: "未充电", onTone: "ok", offTone: "" },
      tyre_pressure_alert: { on: "报警", off: "正常", onTone: "bad", offTone: "ok" },
    };
    this.shadowRoot.querySelectorAll("[data-chip]").forEach((chip) => {
      const key = chip.dataset.chip;
      const valEl = chip.querySelector(".chip-val");
      const id = this._entities?.[key];
      const st = this._hass.states[id];
      if (!st || ["unknown", "unavailable"].includes(st.state)) {
        valEl.textContent = "—"; chip.removeAttribute("data-tone"); return;
      }
      const def = chipDefs[key];
      if (def && id.startsWith("binary_sensor.")) {
        const isOn = st.state === "on";
        valEl.textContent = isOn ? def.on : def.off;
        const tone = isOn ? def.onTone : def.offTone;
        tone ? chip.setAttribute("data-tone", tone) : chip.removeAttribute("data-tone");
      } else if (key === "air_conditioner_state") {
        const on = ["on", "True", "true"].includes(st.state);
        valEl.textContent = on ? "开启" : "关闭";
        on ? chip.setAttribute("data-tone", "ok") : chip.removeAttribute("data-tone");
      } else {
        valEl.textContent = this._value(key); chip.removeAttribute("data-tone");
      }
    });
    const controlsOn = !READ_ONLY_MODE && ["True", "true", "on"].includes(this._hass.states[this._entities?.controls_enabled]?.state);
    this.shadowRoot.querySelectorAll(".action-btn").forEach((b) => {
      const allowed = controlsOn && ENABLED_CONTROL_ACTIONS.has(b.dataset.action) && (b.dataset.action !== "checkin" || CHECKIN_ENABLED);
      b.disabled = !allowed;
      b.title = READ_ONLY_MODE ? "\u53ea\u8bfb\u6a21\u5f0f\uff1a\u8f66\u63a7\u5df2\u7981\u7528" : (!controlsOn ? "\u8f66\u63a7\u672a\u542f\u7528" : (allowed ? "" : "\u8be5\u9879\u672a\u542f\u7528"));
    });
    const note = this.shadowRoot.getElementById("actions-note");
    if (note) note.textContent = controlsOn
      ? "\u5c0f\u53f7\u8f66\u63a7\u5df2\u542f\u7528\uff1a\u9501\u8f66\u3001\u89e3\u9501\u5e76\u542f\u52a8\u3001\u5bfb\u8f66\u3001\u5f00\u5173\u7a7a\u8c03\u53ef\u7528\uff1b\u7b7e\u5230\u4fdd\u6301\u7981\u7528\u3002"
      : "\u8f66\u63a7\u672a\u542f\u7528\uff1a\u8bf7\u5728\u96c6\u6210\u9009\u9879 controls \u4e2d\u5f00\u542f\u540e\u4f7f\u7528\u3002";
    if (note && READ_ONLY_MODE) note.textContent = "\u53ea\u8bfb\u6a21\u5f0f\uff1a\u8f66\u63a7\u4e0e\u7b7e\u5230\u5df2\u7981\u7528\uff0cHA \u4ec5\u8bfb\u53d6\u8f66\u8f86\u72b6\u6001\u3002";
    this.shadowRoot.getElementById("vehicle-state").textContent = this._value("vehicle_state");
    this.shadowRoot.getElementById("service-records").disabled = this._value("orders_coverage") === "—";
  }
}

if (!customElements.get("nio-panorama-card")) {
  customElements.define("nio-panorama-card", NioPanoramaCard);
}
window.customCards = window.customCards || [];
if (!window.customCards.some((card) => card.type === "nio-panorama-card")) {
  window.customCards.push({ type:"nio-panorama-card", name:"NIO 全景看板", preview:true,
    description:"六类车况卡片、四轮胎压胎温与独立采样时间，仅使用 HA 数据" });
}
if (!window.customCards.some((c) => c.type === "nio-car-card")) {
  window.customCards.push({
    type: "nio-car-card",
    name: "NIO Car Card",
    description: "蔚来车辆状态卡：官方渲染图 + 状态图标 + 详情弹窗（ha-nio 集成自带）",
    preview: true,
  });
}
