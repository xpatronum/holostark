// Reserve the centre on every page, even when there is no coordinator in the feed.
function orbitLayout(width, height) {
  const stacked = width < 510;
  const rows = Math.max(1, Math.min(5, Math.floor((height - 16) / 86)));
  const radius = stacked
    ? Math.min(width * 0.3, (height - 150) / 2.3)
    : Math.min(width * 0.205, height * 0.345, 238);
  const capacity = stacked ? 4 : rows * 2;
  function position(i, count) {
    const pair = i % 2;
    const idx = Math.floor(i / 2);
    const paired = Math.ceil((count - pair) / 2);
    if (stacked) {
      return {x: width * (idx + 0.5) / paired, y: pair ? height - 42 : 42};
    }
    const offset = (idx - (paired - 1) / 2) * Math.min((height - 18) / paired, radius * 1.1 + 42);
    const gutter = Math.max(60, width * 0.16);
    const x = gutter + Math.abs(offset) * 0.155;
    return {x: pair ? width - x : x, y: height / 2 + offset};
  }
  return {capacity, radius, position};
}

function drawSky(canvas, width, height, radius, nodes) {
  const scale = Math.min(2, window.devicePixelRatio || 1);
  canvas.width = width * scale;
  canvas.height = height * scale;
  const c = canvas.getContext("2d");
  c.scale(scale, scale);
  c.translate(width / 2, height / 2);
  const tau = 2 * Math.PI;
  function arc(r, color, weight = 1, start = 0, length = tau) {
    c.beginPath();
    c.arc(0, 0, radius * r, start, start + length);
    c.strokeStyle = color;
    c.lineWidth = weight;
    c.stroke();
  }
  const halo = c.createRadialGradient(0, 0, 0, 0, 0, radius * 1.65);
  halo.addColorStop(0, "#0b1b25");
  halo.addColorStop(0.37, "#0a242d");
  halo.addColorStop(0.49, "#1353599c");
  halo.addColorStop(0.75, "#11525d40");
  halo.addColorStop(1, "#10445400");
  c.fillStyle = halo;
  c.fillRect(-width/2, -height/2, width, height);

  for (const node of nodes) {
    const dx = node.x - width / 2, dy = node.y - height / 2 - 13;

    c.save();
    c.rotate(Math.atan2(dy, dx));
    c.strokeStyle = "#54787c";
    c.lineWidth = 1;
    c.beginPath();
    c.moveTo(radius * 1.07, 0);
    c.lineTo(Math.hypot(dx, dy), 0);
    c.stroke();
    c.fillStyle = "#95ede0";
    c.beginPath();
    c.arc(radius * 1.07, 0, 2.4, 0, tau);
    c.fill();
    c.restore();
  }

  // Fine orbital tracks and a luminous point mesh, drawn once per layout change.
  arc(1.26, "#84fff415");
  arc(1.07, "#77eae950");
  arc(0.85, "#9ce9e867");
  arc(0.63, "#64d1ce45");
  for (let i = 0; i < 120; i++) {
    const long = i % 10 === 0;
    arc(long ? 1.002 : 0.99, long ? "#9bf4ee" : "#76d5e265",
        radius * (long ? 0.066 : 0.031), tau * i / 120, 0.009);
  }
  c.shadowColor = "#26eddf";
  c.shadowBlur = 8;
  for (let i = 0; i < 3; i++) {
    const start = (i + 0.11) * tau / 3;
    arc(0.925, "#8efcf1", 1.7, start, 1.20);
    arc(0.925, "#60c1c6a4", 1.7, start + 1.23, 0.38);
    arc(0.925, "#d7fffa", 3, start + 1.66, 0.055);
    arc(0.67, "#68e4deaa", 1, start + 0.4, 1.32);
  }
  c.shadowBlur = 0;
  for (let ring = 0; ring < 18; ring++) {
    for (let i = 0; i < 168; i++) {
      const a = tau * i / 168 + ring * 0.007;
      const wave = Math.sin(a * 4 + ring * 0.26);
      const r = radius * (0.771 + 0.074 * wave + 0.03 * Math.cos(3 * a + ring * 0.2));
      c.fillStyle = "rgba(128,255,239," + (0.33 + 0.21 * wave) + ")";
      c.fillRect(r * Math.cos(a), r * Math.sin(a), 1.15, 1.15);
    }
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
    $("expand").setAttribute("aria-label", on ? "Свернуть карту" : "Развернуть карту");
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
    const layout = orbitLayout(w, h), size = layout.capacity;
    const pages = Math.max(1, Math.ceil(this.crew.length / size));
    this.page = Math.max(0, Math.min(this.page, pages - 1));
    $("pager").hidden = pages <= 1;
    $("page").textContent = (this.page + 1) + " / " + pages;
    $("prev").disabled = !this.page;
    $("next").disabled = this.page === pages - 1;
    const group = this.crew.slice(this.page * size, (this.page + 1) * size);
    const nodes = group.map((agent, i) => ({...agent, ...layout.position(i, group.length)}));
    const hub = document.createElement("strong");
    hub.id = "core";
    hub.textContent = "J.A.R.V.I.S.";
    hub.style.setProperty("--radius", layout.radius + "px");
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
    drawSky($("space"), w, h, layout.radius, nodes);
  }
}
