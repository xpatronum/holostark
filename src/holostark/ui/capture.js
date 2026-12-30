import {bind, t} from "./i18n.js";

// WASAPI runs on the server. Browser capture depends on the current page.
export function configureSources(select, {profile, devices}, name) {
  const browser = () => t("Браузер", "Browser");
  select.replaceChildren();
  if (profile && devices?.mic && devices.loopback) {
    const native = new Option("Windows · AEC", "windows");
    native.title = devices.mic.name;
    select.add(native);
  }
  if (profile && navigator.mediaDevices?.getUserMedia) {
    select.add(bind(new Option("", "browser"), browser));
  }
  select.hidden = select.options.length < 2;
  if (!name) return;
  name.hidden = !select.hidden;
  if (select.hidden) {
    const [only] = select.options;
    bind(name, only?.value === "browser" ? browser : () => only?.text ?? t("Недоступен", "Unavailable"));
    name.title = only?.title ?? "";
  }
}

// Browser input uses the same PCM framing and worklet as the profile page.
export async function capture(onBlock, onLost) {
  if (!navigator.mediaDevices?.getUserMedia) throw Error("Нет доступа к микрофону браузера.");
  const stream = await navigator.mediaDevices.getUserMedia({
    audio:{channelCount:1, echoCancellation:true, noiseSuppression:true, autoGainControl:true}
  });
  let context;
  const close=()=>{
    stream.getTracks().forEach(t=>t.stop());
    context?.close().catch(()=>{});
  };
  try {
    context=new AudioContext({sampleRate:16000});
    await context.resume();
    let node;
    try {
      await Promise.race([context.audioWorklet.addModule("/assets/mic.js"),
        new Promise((_,reject)=>setTimeout(()=>reject(Error("Worklet timeout")),1500))]);
      node=new AudioWorkletNode(context,"voice-pcm");
      node.port.onmessage=e=>onBlock(e.data);
    } catch {
      if(context.sampleRate!==16000) throw Error("Браузер не поддерживает звук 16 кГц.");
      node=context.createScriptProcessor(1024,1,1);
      node.onaudioprocess=e=>onBlock(Int16Array.from(e.inputBuffer.getChannelData(0),
        x=>Math.max(-32768,Math.min(32767,Math.round(x*32768)))).buffer);
    }
    stream.getAudioTracks()[0].onended=onLost;
    context.createMediaStreamSource(stream).connect(node);
    node.connect(context.destination);
    return close;
  } catch(e) {close(); throw e}
}
