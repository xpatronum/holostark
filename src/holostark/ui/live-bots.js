// Original, grid-drawn HoloStark crew. Paths are static. Only the role and pose vary.
const styles = [
  ["lead","#ff987d", /^(codex|lead|coordinator)$|координатор|руководитель/i],
  ["scout","#66d8bd", /search|research|поиск|исследов/i],
  ["scribe","#ffbd67", /^hh$|отклик|writer|текст/i],
  ["review","#88baff", /critic|verif|test|review|проверк/i],
  ["sound","#ee97c2", /audio|sound|звук|голос/i],
  ["build","#c6a3ff", /engineer|coder|dev|программ|код/i],
];

function shape(tag, attrs, parent) {
  const part = document.createElementNS("http://www.w3.org/2000/svg",tag);
  for (const [k,v] of Object.entries(attrs)) part.setAttribute(k,v);
  parent.append(part);
  return part;
}

export function bot(item, host, row) {
  const who = [item.agent,item.role || ""];
  const [role,color] = styles.find(([, ,pattern]) => who.some(value => pattern.test(value))) || styles[5];
  row.style.setProperty("--bot",color);
  const svg = shape("svg",{viewBox:"0 0 34 25","aria-hidden":"true","class":"ls-bot"},host);
  const ink = "#161b28", steel = "#677085", white = "#fff4df", glow = "#adffef", shade = "#0004";
  function draw(parent,parts) {
    for (const [fill,d,cls] of parts) shape("path",{fill,d,...(cls ? {class:cls} : {})},parent);
  }
  draw(svg,[["#0003","M5 22h18v1H5zM8 23h12v1H8z"]]);
  const body = shape("g",{class:"ls-body"},svg);
  draw(body,[
    [steel,"M9 17h4v5H8v-2h1zM15 17h4v3h1v2h-5zM5 13h3v5H6v1H4v-4h1zM20 13h4v5h-3v-2h-1z"],
    [color,"M8 13h12v6h-2v1h-8v-1H8zM7 21h6v1H7zM15 21h6v1h-6zM4 16h3v3H4z"],
    [shade,"M8 13h12v3H8zM18 16h2v3h-2z"],
    [ink,"M11 16h6v2h-6z"],[glow,"M12 16h3v1h-3z"]
  ]);
  const head = shape("g",{class:"ls-head"},body);
  draw(head,[
    [steel,"M13 2h2v4h-2zM3 8h22v5H3z"],
    [color,"M13 1h2v2h-2zM5 6h2V5h14v1h2v8h-2v1H7v-1H5z"],
    [shade,"M21 7h2v7h-2v1H7v-1h14zM13 2h2v1h-2z"],
    ["#fff7","M7 5h12v1H7zM5 6h2v2H5z"],
    [ink,"M7 9h1V8h12v1h1v3h-1v1H8v-1H7z"],
    ["#30384a","M8 8h9v1H8zM7 9h3v1H7z"],
    [white,"M3 9h1v2H3zM23 9h1v2h-1z"]
  ]);
  const eyes = item.state === "done" ? "M10 11v-1h1V9h2v1h1v1h-1v-1h-2v1zM16 11v-1h1V9h2v1h1v1h-1v-1h-2v1z"
    : ["queued","stopped"].includes(item.state) ? "M10 11h3v1h-3zM16 11h3v1h-3z"
    : "M11 9h2v3h-2zM17 9h2v3h-2z";
  draw(head,[[glow,eyes,"ls-eyes"]]);
  const prop = shape("g",{class:"ls-prop"},body);
  const props = {
    lead:[[white,"M22 14h7v6h-7zM29 15h2v3h-2v-1h1v-1h-1z"],["#935c40","M23 14h5v1h-5z"],
      [color,"M23 16h2v2h-2z"],["#fff9","M24 10h1v3h-1zM27 9h1v3h-1z","ls-steam"]],
    scout:[[ink,"M26 16h2v2h2v2h2v2h-3v-2h-2v-2h-1z"],[white,"M22 10h5v1h1v1h1v4h-1v1h-1v1h-5v-1h-1v-1h-1v-4h1v-1h1z"],
      ["#318698","M22 11h5v1h1v4h-1v1h-5v-1h-1v-4h1z"],[glow,"M22 12h3v1h-2v2h-1z"]],
    scribe:[[white,"M20 13h11v7H20z"],["#da8854","M20 13h2v1h2v1h3v-1h2v-1h2v2h-2v1h-2v1h-3v-1h-2v-1h-2z"],
      ["#ef6655","M24 16h3v2h-3z"]],
    review:[[white,"M21 11h9v10h-9z"],[steel,"M23 10h5v3h-5z"],["#169575","M22 16h2v1h1v-1h1v-1h1v-1h2v2h-1v1h-1v1h-1v1h-2v-1h-1v-1h-1z"]],
    sound:[[ink,"M20 12h11v8H20z"],[glow,"M21 15h1v2h-1zM23 13h1v6h-1zM25 14h1v4h-1zM27 15h1v2h-1zM29 14h1v4h-1z"]],
    build:[[steel,"M20 13h11v7H20z"],[ink,"M21 14h9v5h-9z"],[glow,"M22 15h1v1h-1zM23 16h1v1h-1zM22 17h1v1h-1zM25 17h3v1h-3z"],
      [white,"M18 20h14v1H18z"]]
  };
  if (item.state === "blocked") {
    draw(prop,[[color,"M23 11h7v1h1v7h-1v1h-7v-1h-1v-7h1z"],[ink,"M26 12h1v4h-1zM26 17h1v1h-1z"]]);
  } else draw(prop,props[role]);
  if (role === "sound") draw(head,[[white,"M4 7h1V5h2V4h14v1h2v2h1v2h-2V7h-1V6H7v1H6v2H4zM3 9h3v4H3zM22 9h3v4h-3z"]]);
  if (item.state === "done") draw(svg,[[color,"M28 4h1v1h1v1h-1v1h-1V6h-1V5h1zM3 3h1v1H3z"]]);
}
