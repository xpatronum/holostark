import {capture, configureSources} from "./capture.js";
const $ = id => document.getElementById(id);
const token = document.querySelector("meta[name=voice-token]").content;
const score = n => n == null ? "—" : n.toFixed(3).replace(".", ",");
const seconds = n => Math.ceil(n) + " с";
let profile, info, session, addSample = false, output, replyAudio, playing;
let history = Array(80).fill(0);
const canvas = $("wave"), paint = canvas.getContext("2d");
const theme = getComputedStyle(document.documentElement);
const signal = {
  loud: theme.getPropertyValue("--amber"),
  voice: theme.getPropertyValue("--ice"),
  quiet: theme.getPropertyValue("--accent-line"),
};

function wave(db = -90) {
  history.push(Math.min(1, Math.max(0, (db + 65) / 55)));
  history.shift();
  const ratio = window.devicePixelRatio || 1;
  canvas.width = canvas.clientWidth * ratio;
  canvas.height = canvas.clientHeight * ratio;
  const w = canvas.width / 80, h = canvas.height;
  history.forEach((v, i) => {
    paint.fillStyle = v > .02 ? (v > .95 ? signal.loud : signal.voice) : signal.quiet;
    const size = Math.max(2 * ratio, v * h * .95);
    paint.fillRect(i * w, (h - size) / 2, Math.max(1, w * .55), size);
  });
}
function message(text, kind = "") {
  $("message").textContent = text;
  $("message").className = kind;
}
function similarity(n, cutoff = profile.threshold) {
  $("score").textContent = score(n);
  $("fill").style.width = (Math.max(0, n || 0) * 100) + "%";
  $("cut").style.left = cutoff * 100 + "%";
  $("fill").style.background = n >= cutoff ? "var(--ice)" : "var(--amber)";
}
function threshold(value) {
  $("value").textContent = score(value);
  $("cut").style.left = value * 100 + "%";
}
function sourceLabel() {
  const source = $("source").value;
  if (source === "windows") $("device").textContent = info.devices.mic.name + " · звук ПК · SpeexDSP";
  else if (source === "browser") $("device").textContent = "Микрофон браузера по умолчанию · встроенное эхоподавление";
  else $("device").textContent = "Нет доступного источника звука";
}
function draw() {
  const p = profile, recording = Boolean(session);
  const enroll = addSample || !p.ready;
  const canStart = !recording && Boolean($("source").value);
  $("start").disabled = !canStart;
  $("stop").disabled = !recording;
  $("source").disabled = recording;
  $("reset").disabled = recording || p.count === 0;
  $("sample").disabled = recording || !info.reply;
  $("reply").disabled = !info.reply || recording;
  $("noise").disabled = !canStart || !p.ready;
  $("add").hidden = !p.ready || p.count >= p.limit;
  $("add").textContent = addSample ? "К проверке" : "Добавить фразу";
  $("add").disabled = !canStart;
  $("threshold").disabled = recording || !p.ready;
  $("threshold").value = p.threshold;
  $("auto").disabled = recording || !p.manual;
  threshold(p.threshold);
  $("thresholdMode").textContent = p.manual ? "Ручной порог для всех фраз" : "Авто · порог для длинных фраз";
  $("status").textContent = recording ? (session.live ? "Микрофон включён" : "Подключение") :
    (p.ready ? "Профиль готов" : "Настройка");
  $("status").classList.toggle("active", recording);
  $("status").classList.toggle("ready", p.ready);
  $("count").textContent = p.count + " / " + Math.max(p.required, p.count);
  $("steps").replaceChildren(...Array.from({length:Math.max(p.required,p.count)}, (_, i) => {
    const node = document.createElement("span");
    if (i < p.count) node.className = "done";
    return node;
  }));
  $("guide").textContent = p.ready ?
    "Профиль готов. Можно добавить ещё одну фразу с другого расстояния или с другой интонацией." :
    "Запишите три фразы в тишине, по одной за раз. Говорите с обычного расстояния до микрофона.";
  $("start").textContent = enroll ? "Записать фразу " + (p.count + 1) : "Включить микрофон";
  if (session?.mode === "noise") {
    $("label").textContent = "Проверка фона";
    $("prompt").textContent = "Включите фильм и помолчите 20 секунд.";
  } else {
    $("label").textContent = enroll ? "Прочитайте вслух после старта" : "Скажите, например";
    $("prompt").textContent = enroll ? info.phrases[p.count] : "Джарвис, ты меня слышишь? Проверь связь.";
  }
  $("partial").hidden = true;
  sourceLabel();
}
async function request(path, data) {
  const r = await fetch(path, data ? {method:"POST", headers:{"Content-Type":"application/json","X-Voice-Token":token},
    body:JSON.stringify(data)} : {});
  const body = await r.json();
  if (!r.ok) throw Error(body.error || "Обновите страницу");
  return body;
}
async function change(data) {
  try {
    profile = await request("/api/profile",data);
    if (data.reset) {
      addSample = false;
      $("list").replaceChildren();
      $("noiseResult").textContent = "";
      similarity(null);
    }
    message(data.reset ? "Профиль удалён." : "Новый порог сохранён.");
  } catch (e) { message(e.message,"warn"); }
  draw();
}
async function loadReply() {
  if (!output) output = new AudioContext();
  await output.resume();
  if (!replyAudio) replyAudio = await output.decodeAudioData(await (await fetch("/assets/response.wav")).arrayBuffer());
}
async function play() {
  try {
    await loadReply();
    if (session) return;
    playing?.stop();
    playing = output.createBufferSource();
    playing.buffer = replyAudio;
    playing.connect(output.destination);
    playing.start();
  } catch { message("Не удалось воспроизвести ответ. Проверьте разрешение на звук.","warn"); }
}
function result(s, event) {
  s.results++;
  if (s.mode === "noise") {
    if (event.score != null) s.max = Math.max(s.max ?? -1, event.score);
    if (event.matched) s.falseHits++;
    noiseStats(s);
  }
  similarity(event.score, event.threshold);
  const row = document.createElement("div");
  row.className = "event";
  const time = document.createElement("time");
  time.textContent = new Date().toLocaleTimeString("ru-RU");
  const mark = document.createElement("b");
  mark.className = event.matched && s.mode !== "noise" ? "ok" : "warn";
  mark.textContent = (s.mode === "noise" ? (event.matched ? "Ложное" : "Фон") :
    (event.matched ? "Мой голос" : "Отклонено")) + " · " + score(event.score);
  const text = document.createElement("span");
  const cutoff = event.score == null ? "" : " · порог " + score(event.threshold);
  text.textContent = (event.text || event.reason) + cutoff;
  row.append(time,mark,text);
  if (!$("list").querySelector(".event")) $("list").replaceChildren();
  $("list").prepend(row);
  if ($("list").children.length > 12) $("list").lastChild.remove();
  $("partial").hidden = true;
  if (s.mode === "noise") return;
  if (event.wake) {
    s.answer = $("reply").checked;
    message("Голос совпал. Джарвис услышал обращение.", "ok");
  } else if (event.matched) message("Голос совпал. Начните фразу со слова «Джарвис», чтобы услышать ответ.", "ok");
  else message(event.reason, "warn");
}
function noiseStats(s) {
  $("noiseResult").textContent = "Фраз — " + s.results + ". Ложных совпадений — " + s.falseHits +
    ". Максимальное сходство — " + score(s.max) + "." +
    (s.falseHits > 0 ? " Повысьте порог и повторите тест." : "");
}
function cleanup(s) {
  clearTimeout(s.timer);
  s.closeCapture?.();
  if (s.ws?.readyState === WebSocket.OPEN) {
    s.ws.send("stop");
    s.ws.close();
  } else if (s.ws?.readyState === WebSocket.CONNECTING) s.ws.close();
}
function end(s, error) {
  if (s !== session) return;
  session = null;
  cleanup(s);
  if (s.mode === "noise") noiseStats(s);
  $("level").textContent = "Вход · —";
  $("render").textContent = "Фон · —";
  $("vad").textContent = "Ожидание";
  $("timer").textContent = "16 кГц";
  if (error) message(error,"warn");
  else if (!s.results) message("Речь не обнаружена. Проверьте микрофон и повторите запись.");
  else if (s.mode === "noise") message("Проверка фона закончена.");
  history.fill(0);
  wave();
  draw();
  if (s.answer) play();
}
async function browserCapture(s) {
  s.closeCapture = await capture(data => {
    if (session !== s || !s.accept || s.ws.readyState !== WebSocket.OPEN) return;
    if (s.ws.bufferedAmount > 64000) return end(s,"Обработка не успевает за микрофоном. Повторите запись.");
    s.ws.send(data);
  }, () => end(s,"Микрофон отключён."));
  if (session !== s) s.closeCapture();
}
function meter(s,e) {
  if (!s.live) {
    s.started = performance.now();
    s.live = true;
    draw();
    message(s.mode === "noise" ? "Не говорите во время проверки." :
      (s.mode === "enroll" ? "Говорите. После фразы помолчите секунду." : "Слушаю. Скажите фразу целиком."),"ok");
  }
  const elapsed = (performance.now()-s.started)/1000;
  $("timer").textContent = seconds(Math.max(0,info.limits[s.mode]-elapsed));
  $("level").textContent = "Вход " + Math.round(e.db) + " дБ";
  $("render").textContent = "Фон " + (e.ref == null ? "—" : Math.round(e.ref) + " дБ");
  $("vad").textContent = e.speech ? "Речь · " + e.seconds.toFixed(1) + " с" : "Слушаю";
  wave(e.db);
  if (e.speech) {
    similarity(e.score);
    $("partial").hidden = !e.text;
    $("partial").textContent = e.text;
  }
  if (e.db > -70) s.hasSignal = true;
  if (!s.hasSignal && elapsed > 4 && !s.results && s.mode !== "noise") {
    message("Очень тихо. Если вы говорите, проверьте микрофон или выберите другой источник.","warn");
  } else if (s.hasSignal && !s.results && $("message").className === "warn") message("Сигнал есть, говорите.");
}
async function start(mode) {
  if (session) return;
  playing?.stop();
  const source = $("source").value;
  const s = session = {mode,results:0,falseHits:0};
  draw();
  similarity(null);
  message("Подключаю микрофон. Дождитесь сигнала «Слушаю»…");
  if (mode === "listen" && $("reply").checked) loadReply().catch(()=>{});
  if (mode === "noise") $("noiseResult").textContent = "";
  try {
    s.timer = setTimeout(()=>end(s, "Микрофон не отвечает. Повторите запись."),18000);
    if (source === "browser") await browserCapture(s);
    if (session !== s) return;
    const ws = s.ws = new WebSocket("ws://" + location.host + "/listen");
    ws.onopen = () => ws.send(JSON.stringify({token,mode,source}));
    ws.onmessage = m => {
      if (s !== session) return;
      const e = JSON.parse(m.data);
      switch (e.type) {
        case "ready":
          s.accept = true;
          clearTimeout(s.timer);
          s.timer = setTimeout(()=>end(s,"Запись завершена по таймеру."), (info.limits[mode]+8)*1000);
          break;
        case "meter": meter(s,e); break;
        case "result": result(s,e); break;
        case "enrolled":
          profile = e.profile;
          addSample = false;
          s.results++;
          message(profile.ready ? "Профиль сохранён. Теперь проверьте обращение к Джарвису." :
                  "Образец принят. Запишите следующую фразу.","ok");
          break;
        case "error": end(s,e.message); break;
        case "end": end(s); break;
      }
    };
    ws.onclose = () => end(s,"Соединение прервано. Обновите страницу.");
    ws.onerror = () => end(s,"Сервер недоступен. Обновите страницу.");
  } catch (e) {
    end(s,e.name === "NotAllowedError" ? "Разрешите доступ к микрофону в настройках сайта." : e.message);
  }
}
$("start").onclick = () => start(!profile.ready || addSample ? "enroll" : "listen");
$("stop").onclick = () => session && end(session, "Запись остановлена.");
$("noise").onclick = () => start("noise");
$("source").onchange = sourceLabel;
$("sample").onclick = play;
$("add").onclick = () => {
  addSample = !addSample;
  draw();
  message(addSample ? "Нажмите кнопку под фразой для начала записи." : "Включите микрофон и произнесите команду.");
};
$("reset").onclick = () => { if (confirm("Удалить все образцы голосового профиля и сбросить порог?")) change({reset:true}); };
$("auto").onclick = () => change({threshold:null});
$("threshold").oninput = e => threshold(Number(e.target.value));
$("threshold").onchange = e => change({threshold:Number(e.target.value)});
$("clear").onclick = () => $("list").replaceChildren();
window.addEventListener("pagehide",()=>{ if (session) cleanup(session); });
function clock() {
  $("clock").textContent = new Date().toLocaleTimeString("ru-RU");
}
clock();
setInterval(clock,1000);
new ResizeObserver(()=>wave()).observe(canvas);
request("/api/status").then(r=>{
  info=r;
  $("linkDot").classList.add("on");
  $("linkState").textContent = "На связи";
  configureSources($("source"), r);
  if (!r.reply) $("reply").checked=false;
  if (!r.profile) {
    document.querySelectorAll("button,select,input").forEach(el => el.disabled = true);
    $("status").textContent = "Микрофон отключён";
    $("label").textContent = "Микрофон недоступен";
    $("guide").textContent = "Настройка голоса доступна после подключения микрофона.";
    return message("Для настройки профиля установите модели и зависимости микрофона.","warn");
  }
  profile=r.profile;
  draw();
  if (!$("source").value) return message("Этот браузер не поддерживает доступ к микрофону. Откройте профиль в другом браузере.","warn");
  message(r.busy ? "Микрофон уже используется в другой вкладке." :
    (profile.ready ? "Нажмите «Включить микрофон» и произнесите команду." :
      "Выключите фильм на время настройки. Дождитесь «Слушаю» и прочитайте фразу."));
}).catch(()=>{
  $("linkDot").classList.remove("on");
  $("linkState").textContent = "Нет связи";
  $("status").textContent = "Профиль недоступен";
  $("label").textContent = "Микрофон недоступен";
  message("Нет соединения с сервером. Обновите страницу.","warn");
});
