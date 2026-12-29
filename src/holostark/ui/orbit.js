import {label} from "./i18n.js";

// Reserve the centre on every page, even when there is no coordinator in the feed.
function orbitLayout(width, height, agents) {
  const stacked = width < 510;
  const rows = Math.max(1, Math.min(5, Math.floor((height - 16) / 86)));
  const capacity = stacked ? 4 : rows * 2;
  const pager = stacked && agents > capacity ? 34 : 0;
  const radius = stacked
    ? Math.max(0, Math.min(width * 0.3, (height - 150 - 2 * pager) / 2.3))
    : Math.min(width * 0.205, height * 0.345, 238);
  function position(i, count) {
    const pair = i % 2;
    const idx = Math.floor(i / 2);
    const paired = Math.ceil((count - pair) / 2);
    if (stacked) {
      return {x: width * (idx + 0.5) / paired, y: pair ? height - 42 - pager : 42};
    }
    const offset = (idx - (paired - 1) / 2) * Math.min((height - 18) / paired, radius * 1.1 + 42);
    const gutter = Math.max(60, width * 0.16);
    const x = gutter + Math.abs(offset) * 0.155;
    return {x: pair ? width - x : x, y: height / 2 + offset};
  }
  return {capacity, radius, position};
}

function drawLinks(canvas, width, height, radius, nodes) {
  const scale = Math.min(2, window.devicePixelRatio || 1);
  canvas.width = width * scale;
  canvas.height = height * scale;
  const c = canvas.getContext("2d");
  c.scale(scale, scale);
  c.translate(width / 2, height / 2);
  const accent = getComputedStyle(canvas).getPropertyValue("--ice").trim();
  for (const node of nodes) {
    const dx = node.x - width / 2, dy = node.y - height / 2 - 13;

    c.save();
    c.rotate(Math.atan2(dy, dx));
    c.strokeStyle = "#67686d";
    c.lineWidth = 1;
    c.beginPath();
    c.moveTo(radius * 1.07, 0);
    c.lineTo(Math.hypot(dx, dy), 0);
    c.stroke();
    c.fillStyle = accent;
    c.beginPath();
    c.arc(radius * 1.07, 0, 2.4, 0, 2 * Math.PI);
    c.fill();
    c.restore();
  }
}

export class Orbit {
  page = 0;
  crew = [];

  constructor(get, inspect) {
    this.get = get;
    this.inspect = inspect;
    get("prev").onclick = () => { this.page--; this.draw(); };
    get("next").onclick = () => { this.page++; this.draw(); };
    get("expand").onclick = () => this.expand(!get("mapPanel").classList.contains("expanded"));
    new ResizeObserver(() => this.draw()).observe(get("map"));
  }

  expand(on) {
    const $ = this.get;
    $("mapPanel").classList.toggle("expanded", on);
    $("expand").setAttribute("aria-pressed", String(on));
    if (on) label($("expand"),"Свернуть карту","Collapse map","aria-label");
    else label($("expand"),"Развернуть карту","Expand map","aria-label");
    $("expand").querySelector("use").setAttribute("href", on ? "#collapse" : "#expand-icon");
  }

  show(cards, run) {
    if (this.run !== run) this.page = 0;
    this.run = run;
    this.crew = cards;
    this.draw();
  }

  draw() {
    const $ = this.get, map = $("map"), w = map.clientWidth, h = map.clientHeight;
    if (!w || !h) return;
    const layout = orbitLayout(w, h, this.crew.length), size = layout.capacity;
    const pages = Math.max(1, Math.ceil(this.crew.length / size));
    this.page = Math.max(0, Math.min(this.page, pages - 1));
    $("pager").hidden = pages <= 1;
    $("page").textContent = (this.page + 1) + " / " + pages;
    $("prev").disabled = !this.page;
    $("next").disabled = this.page === pages - 1;
    const group = this.crew.slice(this.page * size, (this.page + 1) * size);
    const nodes = group.map((agent, i) => ({...agent, ...layout.position(i, group.length)}));
    const hub = document.createElement("img");
    hub.id = "core";
    hub.src = "/assets/prism.svg";
    hub.alt = "J.A.R.V.I.S.";
    hub.style.width = (layout.radius * 2.15) + "px";
    $("nodes").replaceChildren(hub);
    nodes.forEach((agent, i) => {
      const button = document.createElement("button");
      button.className = "node";
      button.dataset.state = agent.state;
      button.style.left = agent.x + "px";
      button.style.top = agent.y + "px";
      button.title = agent.callsign + " · " + agent.title;
      const icon = $("expand").querySelector("svg").cloneNode(true);
      icon.querySelector("use").setAttribute("href", "#" + ["shield","chip","prism","bolt"][i % 4]);
      const label = document.createElement("span");
      label.textContent = agent.callsign;
      button.append(icon, label);
      button.onclick = () => this.inspect(agent);
      $("nodes").append(button);
    });
    drawLinks($("space"), w, h, layout.radius, nodes);
  }
}
