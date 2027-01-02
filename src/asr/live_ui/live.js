import {bind, label, locale, onLanguageChange, serverMessage, t} from "./i18n.js";
import {activationGuide, capture, configureSources, ProviderSelection} from "./capture.js";
const $ = id => document.getElementById(id);
const token = document.querySelector("meta[name=voice-token]").content;
const score = n => n == null ? "—" : n.toFixed(3).replace(".", t(",", "."));
const seconds = n => Math.ceil(n) + t(" с", " s");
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
function message(ru, en, kind = "") {
  bind($("message"), () => en ? t(ru,en) : serverMessage(ru));
  $("message").className = kind;
}
function similarity(n, cutoff = profile.threshold) {
  bind($("score"), () => score(n));
  $("fill").style.width = (Math.max(0, n || 0) * 100) + "%";
  $("cut").style.left = cutoff * 100 + "%";
  $("fill").style.background = n >= cutoff ? "var(--ice)" : "var(--amber)";
}
function threshold(value) {
  bind($("value"), () => score(value));
  $("cut").style.left = value * 100 + "%";
}
function sourceLabel() {
  const source = $("source").value;
  if (source === "windows") bind($("device"), () => info.devices.mic.name + t(" · звук ПК · эхоподавление"," · PC audio · echo cancellation"));
  else if (source === "browser") label($("device"), "Микрофон браузера по умолчанию · встроенное эхоподавление",
    "Default browser microphone · built-in echo cancellation");
  else label($("device"), "Нет доступного источника звука","No audio source available");
}
function draw() {
  const p = profile, recording = Boolean(session);
  const enroll = addSample || !p.ready;
  const canStart = !recording && Boolean($("source").value && $("asr").value);
  $("start").disabled = !canStart;
  $("stop").disabled = !recording;
  $("source").disabled = recording;
  $("asr").disabled = recording;
  $("reset").disabled = recording || p.count === 0;
  $("sample").disabled = recording || !info.reply;
  $("reply").disabled = !info.reply || recording;
  $("noise").disabled = !canStart || !p.ready;
  $("add").hidden = !p.ready || p.count >= p.limit;
  bind($("add"), () => addSample ? t("К проверке","Back to testing") : t("Добавить фразу","Add a phrase"));
  $("add").disabled = !canStart;
  $("threshold").disabled = recording || !p.ready;
  $("threshold").value = p.threshold;
  $("auto").disabled = recording || !p.manual;
  threshold(p.threshold);
  bind($("thresholdMode"), () => p.manual ? t("Ручной порог для всех фраз","Manual threshold for all phrases") :
    t("Авто · порог для длинных фраз","Auto · long phrase threshold"));
  bind($("status"), () => recording ?
    (session?.live ? t("Микрофон включён","Microphone on") : t("Подключение","Connecting")) :
    (p.ready ? t("Профиль готов","Profile ready") : t("Настройка","Setup")));
  $("status").classList.toggle("active", recording);
  $("status").classList.toggle("ready", p.ready);
  $("count").textContent = p.count + " / " + Math.max(p.required, p.count);
  $("steps").replaceChildren(...Array.from({length:Math.max(p.required,p.count)}, (_, i) => {
    const node = document.createElement("span");
    if (i < p.count) node.className = "done";
    return node;
  }));
  if (p.ready) label($("guide"),
    "Профиль готов. Можно добавить ещё одну фразу с другого расстояния или с другой интонацией.",
    "Your profile is ready. Try adding a phrase from a different distance or in a different tone.");
  else label($("guide"),
    "Запишите фразы в тишине, по одной за раз. Говорите с обычного расстояния до микрофона.",
    "Record phrases in a quiet room, one at a time. Stay at your usual distance from the microphone.");
  bind($("start"), () => enroll ? t("Записать фразу ","Record phrase ") + (p.count + 1) :
    t("Включить микрофон","Turn on microphone"));
  const prompt = $("prompt");
  if (session?.mode === "noise") {
    label($("label"),"Проверка фона","Background noise test");
    label(prompt,"Включите фильм и помолчите 20 секунд.","Play a movie and stay silent for 20 seconds.");
    prompt.removeAttribute("lang");
  } else {
    bind($("label"), () => enroll ? t("Прочитайте вслух после старта","Read aloud in Russian when recording starts") :
      t("Проверка голоса","Voice test"));
    // The recognizer checks the exact enrollment phrase supplied by the server.
    if (enroll) prompt.lang = "ru";
    else prompt.removeAttribute("lang");
    bind(prompt, () => enroll ? info.phrases[p.count] : activationGuide(info));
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
      label($("noiseResult"),"","");
      similarity(null);
      message("Профиль удалён.","Profile deleted.");
    } else message("Новый порог сохранён.","Threshold saved.");
  } catch (e) { message(e.message,null,"warn"); }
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
  } catch {
    message("Не удалось воспроизвести ответ. Проверьте разрешение на звук.",
      "Couldn’t play the reply. Check audio permissions.","warn");
  }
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
  const now = new Date(), noise = s.mode === "noise";
  bind(time, () => now.toLocaleTimeString(locale(),{hourCycle:"h23"}));
  const mark = document.createElement("b");
  mark.className = event.matched && !noise ? "ok" : "warn";
  bind(mark, () => (noise ? (event.matched ? t("Ложное","False match") : t("Фон","Noise")) :
    (event.matched ? t("Мой голос","My voice") : t("Отклонено","Rejected"))) + " · " + score(event.score));
  const text = document.createElement("span");
  bind(text, () => (event.text || serverMessage(event.reason)) +
    (event.score == null ? "" : t(" · порог "," · threshold ") + score(event.threshold)));
  row.append(time,mark,text);
  if (!$("list").querySelector(".event")) $("list").replaceChildren();
  $("list").prepend(row);
  if ($("list").children.length > 12) $("list").lastChild.remove();
  $("partial").hidden = true;
  if (s.mode === "noise") return;
  if (event.matched && (event.wake || (event.manual && event.text?.trim()))) {
    s.answer = $("reply").checked;
    message("Голос совпал. Команда распознана.", "Voice matched. Command recognized.", "ok");
  } else if (event.matched) message("Голос совпал. Повторите команду по подсказке.",
    "Voice matched. Follow the prompt to repeat your command.", "ok");
  else message(event.reason, null, "warn");
}
function noiseStats({results,falseHits,max}) {
  bind($("noiseResult"), () => t("Фраз — ","Phrases — ") + results + t(". Ложных совпадений — ",". False matches — ") +
    falseHits + t(". Максимальное сходство — ",". Highest similarity — ") + score(max) + "." +
    (falseHits > 0 ? t(" Повысьте порог и повторите тест."," Raise the threshold and test again.") : ""));
}
function cleanup(s) {
  clearTimeout(s.timer);
  s.closeCapture?.();
  if (s.ws?.readyState === WebSocket.OPEN) {
    s.ws.send("stop");
    s.ws.close();
  } else if (s.ws?.readyState === WebSocket.CONNECTING) s.ws.close();
}
function resetMeters() {
  label($("level"), "Вход · —", "Input · —");
  label($("render"), "Фон · —", "Noise · —");
  label($("vad"), "Ожидание", "Idle");
  label($("timer"), "16 кГц", "16 kHz");
}
function end(s, error, en) {
  if (s !== session) return;
  session = null;
  cleanup(s);
  if (s.mode === "noise") noiseStats(s);
  resetMeters();
  if (error) message(error,en,"warn");
  else if (!s.results) message("Речь не обнаружена. Проверьте микрофон и повторите запись.",
    "No speech detected. Check the microphone and try recording again.");
  else if (s.mode === "noise") message("Проверка фона закончена.","Background noise test complete.");
  history.fill(0);
  wave();
  draw();
  if (s.answer) play();
}
async function browserCapture(s) {
  s.closeCapture = await capture(data => {
    if (session !== s || !s.accept || s.ws.readyState !== WebSocket.OPEN) return;
    if (s.ws.bufferedAmount > 64000) return end(s,"Обработка не успевает за микрофоном. Повторите запись.",
      "Audio processing fell behind. Try recording again.");
    s.ws.send(data);
  }, () => end(s,"Микрофон отключён.","Microphone disconnected."));
  if (session !== s) s.closeCapture();
}
function meter(s,e) {
  if (!s.live) {
    s.started = performance.now();
    s.live = true;
    draw();
    if (s.mode === "noise") message("Не говорите во время проверки.","Stay silent during the test.","ok");
    else if (s.mode === "enroll") message("Говорите. После фразы помолчите секунду.",
      "Speak now. Pause for a second after the phrase.","ok");
    else message("Слушаю. Скажите фразу целиком.","Listening. Say the full phrase.","ok");
  }
  const elapsed = (performance.now()-s.started)/1000;
  const left = Math.max(0,info.limits[s.mode]-elapsed);
  bind($("timer"), () => seconds(left));
  bind($("level"), () => t("Вход ","Input ") + Math.round(e.db) + t(" дБ"," dB"));
  bind($("render"), () => t("Фон ","Noise ") + (e.ref == null ? "—" : Math.round(e.ref) + t(" дБ"," dB")));
  bind($("vad"), () => e.speech ? t("Речь · ","Speech · ") + e.seconds.toFixed(1).replace(".",t(",",".")) +
    t(" с"," s") : t("Слушаю","Listening"));
  wave(e.db);
  if (e.speech) {
    similarity(e.score);
    $("partial").hidden = !e.text;
    $("partial").textContent = e.text;
  }
  if (e.db > -70) s.hasSignal = true;
  if (!s.hasSignal && elapsed > 4 && !s.results && s.mode !== "noise") {
    message("Очень тихо. Если вы говорите, проверьте микрофон или выберите другой источник.",
      "The signal is very quiet. If you’re speaking, check your microphone or select another source.","warn");
  } else if (s.hasSignal && !s.results && $("message").className === "warn") message("Сигнал есть, говорите.","Signal detected. Speak now.");
}
async function start(mode) {
  if (session) return;
  playing?.stop();
  const source = $("source").value, asr = $("asr").value;
  if (!source || !asr) return;
  const s = session = {mode,results:0,falseHits:0};
  draw();
  similarity(null);
  message("Подключаю микрофон. Дождитесь сигнала «Слушаю»…","Connecting microphone. Wait for “Listening”…");
  if (mode === "listen" && $("reply").checked) loadReply().catch(()=>{});
  if (mode === "noise") label($("noiseResult"),"","");
  try {
    s.timer = setTimeout(()=>end(s, "Микрофон не отвечает. Повторите запись.",
      "Microphone not responding. Try recording again."),18000);
    if (source === "browser") await browserCapture(s);
    if (session !== s) return;
    const ws = s.ws = new WebSocket("ws://" + location.host + "/listen");
    ws.onopen = () => ws.send(JSON.stringify({token,mode,source,asr}));
    ws.onmessage = m => {
      if (s !== session) return;
      const e = JSON.parse(m.data);
      switch (e.type) {
        case "ready":
          s.accept = true;
          clearTimeout(s.timer);
          s.timer = setTimeout(()=>end(s,"Запись завершена по таймеру.","Recording time is up."), (info.limits[mode]+8)*1000);
          break;
        case "meter": meter(s,e); break;
        case "result": result(s,e); break;
        case "enrolled":
          profile = e.profile;
          addSample = false;
          s.results++;
          if (profile.ready) message("Профиль сохранён. Теперь попробуйте голосовую команду.",
            "Profile saved. Try a voice command now.","ok");
          else message("Образец принят. Запишите следующую фразу.","Sample accepted. Record the next phrase.","ok");
          break;
        case "error": end(s,e.message); break;
        case "end": end(s); break;
      }
    };
    ws.onclose = () => end(s,"Соединение прервано. Обновите страницу.","Connection lost. Reload the page.");
    ws.onerror = () => end(s,"Сервер недоступен. Обновите страницу.","Server unavailable. Reload the page.");
  } catch (e) {
    if (e.name === "NotAllowedError") end(s,"Разрешите доступ к микрофону в настройках сайта.",
      "Allow microphone access in site settings.");
    else end(s,e.message);
  }
}
$("start").onclick = () => start(!profile.ready || addSample ? "enroll" : "listen");
$("stop").onclick = () => session && end(session, "Запись остановлена.","Recording stopped.");
$("noise").onclick = () => start("noise");
$("source").onchange = sourceLabel;
$("sample").onclick = play;
$("add").onclick = () => {
  addSample = !addSample;
  draw();
  if (addSample) message("Нажмите кнопку под фразой для начала записи.","Press the button below the phrase to start recording.");
  else message("Включите микрофон и произнесите команду.","Turn on the microphone and say a command.");
};
$("reset").onclick = () => {
  if (confirm(t("Удалить все образцы голосового профиля и сбросить порог?",
    "Delete all voice samples and reset the threshold?"))) change({reset:true});
};
$("auto").onclick = () => change({threshold:null});
$("threshold").oninput = e => threshold(Number(e.target.value));
$("threshold").onchange = e => change({threshold:Number(e.target.value)});
$("clear").onclick = () => $("list").replaceChildren();
window.addEventListener("pagehide",()=>{ if (session) cleanup(session); });
function clock() {
  $("clock").textContent = new Date().toLocaleTimeString(locale(),{hourCycle:"h23"});
}
onLanguageChange(clock);
resetMeters();
clock();
setInterval(clock,1000);
new ResizeObserver(()=>wave()).observe(canvas);
request("/api/status").then(r=>{
  info=r;
  $("linkDot").classList.add("on");
  label($("linkState"),"На связи","Connected");
  const providers = Object.entries(r.providers?.asr || {});
  $("profileNav").hidden=!r.profile || r.microphone===false || !providers.length;
  if ($("profileNav").hidden) {
    document.querySelectorAll("main :is(button,select,input)").forEach(el => el.disabled = true);
    label($("status"),"Профиль недоступен","Profile unavailable");
    if (!r.microphone || !providers.length) {
      label($("label"),"Микрофон недоступен","Microphone unavailable");
      label($("guide"),"Для настройки профиля нужен голосовой ввод.","Voice input is required to set up a profile.");
      return message("Проверьте настройки микрофона и распознавания речи.",
        "Check the microphone and speech recognition settings.","warn");
    }
    label($("label"),"Проверка голоса отключена","Voice verification off");
    label($("guide"),"Для настройки профиля подключите сервис проверки голоса.",
      "Connect a speaker verification service to set up a profile.");
    return message("В диалоге можно использовать микрофон без профиля.",
      "You can use the microphone in chat without a profile.");
  }
  for (const [id,name] of providers) $("asr").add(new Option(name === id ? name : `${name} (${id})`,id));
  ProviderSelection.recognition($("asr")).restore(r.default_asr);
  $("asrSetting").hidden = false;
  configureSources($("source"), r);
  if (!r.reply) $("reply").checked=false;
  profile=r.profile;
  draw();
  if (!$("source").value) return message("Этот браузер не поддерживает доступ к микрофону. Откройте профиль в другом браузере.",
    "Microphone access is unavailable in this browser. Open your profile in another browser.","warn");
  if (r.busy) message("Микрофон уже используется в другой вкладке.","Another tab is using the microphone.");
  else if (profile.ready) message("Нажмите «Включить микрофон» и произнесите команду.",
    "Click “Turn on microphone” and say a command.");
  else message("Выключите фильм на время настройки. Дождитесь «Слушаю» и прочитайте фразу.",
    "Pause any background audio. Wait for “Listening”, then read the phrase.");
}).catch(()=>{
  $("linkDot").classList.remove("on");
  label($("linkState"),"Нет связи","Offline");
  label($("status"),"Профиль недоступен","Profile unavailable");
  label($("label"),"Микрофон недоступен","Microphone unavailable");
  message("Нет соединения с сервером. Обновите страницу.","Can’t reach the server. Reload the page.","warn");
});
