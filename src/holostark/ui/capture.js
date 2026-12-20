// Browser input uses the same PCM framing and worklet as the voice profile page.
export async function capture(onBlock, onLost, signal) {
  if (!navigator.mediaDevices?.getUserMedia) throw Error("Нет доступа к микрофону браузера.");
  const stream = await navigator.mediaDevices.getUserMedia({
    audio:{channelCount:1, echoCancellation:true, noiseSuppression:true, autoGainControl:true}
  });
  const track=stream.getAudioTracks()[0];
  let context,closed=false;
  const close=()=>{
    if(closed)return;
    closed=true;
    signal?.removeEventListener("abort",close);
    track.onended=null;
    stream.getTracks().forEach(t=>t.stop());
    context?.close().catch(()=>{});
  };
  try {
    // Permission prompts and worklet loading may finish after a manual mute.
    signal?.throwIfAborted();
    signal?.addEventListener("abort",close,{once:true});
    track.onended=()=>onLost();
    context=new AudioContext({sampleRate:16000});
    await context.resume();
    signal?.throwIfAborted();
    let node;
    try {
      await Promise.race([context.audioWorklet.addModule("/assets/mic.js"),
        new Promise((_,reject)=>setTimeout(()=>reject(Error("Worklet timeout")),1500))]);
      node=new AudioWorkletNode(context,"voice-pcm");
      node.port.onmessage=e=>onBlock(e.data);
      node.onprocessorerror=()=>{if(!closed)onLost()};
    } catch {
      if(context.sampleRate!==16000) throw Error("Браузер не поддерживает звук 16 кГц.");
      node=context.createScriptProcessor(1024,1,1);
      node.onaudioprocess=e=>onBlock(Int16Array.from(e.inputBuffer.getChannelData(0),
        x=>Math.max(-32768,Math.min(32767,Math.round(x*32768)))).buffer);
    }
    signal?.throwIfAborted();
    if(track.readyState==="ended")throw new DOMException("Микрофон отключён.","NotReadableError");
    context.createMediaStreamSource(stream).connect(node);
    node.connect(context.destination);
    return close;
  } catch(e) {close(); throw e}
}
