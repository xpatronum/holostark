// The image is static. Signal samples briefly raise its brightness, with CSS
// handling the fade even when a microphone or playback stream abruptly ends.
export function reactor(image,samples) {
  const reduced = matchMedia("(prefers-reduced-motion: reduce)");
  const history=new Float32Array(39);
  let decay, last=-Infinity;
  return level => {
    if (reduced.matches || !Number.isFinite(level)) return;
    const now=performance.now();
    if(now-last<32)return;
    last=now;
    const strength = Math.min(1, Math.max(0, level));
    image.style.setProperty("--pulse", strength.toFixed(2));
    history.copyWithin(0,1);
    history[history.length-1]=strength;
    let path="";
    history.forEach((value,i)=>{
      const height=Math.round(value*12);
      if(height)path+="M"+(i*4+2)+" "+(14-height)+"v"+(2*height);
    });
    samples.setAttribute("d",path);
    clearTimeout(decay);
    decay=setTimeout(()=>{
      image.style.removeProperty("--pulse");
      history.fill(0);
      samples.removeAttribute("d");
    },300);
  };
}
