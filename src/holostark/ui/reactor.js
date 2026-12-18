// The rings are drawn in device pixels. Signal and playback levels drive the glow.
export function reactor(canvas) {
  const c = canvas.getContext("2d"), tau = Math.PI * 2;
  const reduced = matchMedia("(prefers-reduced-motion: reduce)");
  let level = 0, target = 0, then = 0;
  function ring(radius, width, color, start=0, end=tau) {
    c.strokeStyle = color; c.lineWidth = width;
    c.beginPath(); c.arc(0,0,radius,start,end); c.stroke();
  }
  function ticks(radius, n, length, width, color, step=1) {
    c.save(); c.strokeStyle=color; c.lineWidth=width; c.beginPath();
    for(let i=0;i<n;i++) {
      if(i%step===0) { c.moveTo(radius,0); c.lineTo(radius+length,0); }
      c.rotate(tau/n);
    }
    c.stroke(); c.restore();
  }
  function radial(radius, stops) {
    const gradient = c.createRadialGradient(0,0,0,0,0,radius);
    stops.forEach(([at,color])=>gradient.addColorStop(at,color));
    c.fillStyle = gradient;
    c.beginPath(); c.arc(0,0,radius,0,tau); c.fill();
  }
  function frame(now) {
    requestAnimationFrame(frame);
    if (canvas.offsetWidth===0 || now-then < (reduced.matches?250:42)) return;
    then=now;
    const dpr=Math.min(devicePixelRatio||1,2), w=Math.round(canvas.clientWidth*dpr), h=Math.round(canvas.clientHeight*dpr);
    if(canvas.width!==w || canvas.height!==h) { canvas.width=w; canvas.height=h; }
    level+=(target-level)*.24;
    target*=.86;
    const t=reduced.matches?0:now/1000, s=Math.min(w/440,h/402);
    if(!s)return;
    c.setTransform(s,0,0,s,w/2,h/2); c.clearRect(-w/s,-h/s,2*w/s,2*h/s);
    radial(245,[[0,"#1faaca66"],[.53,"#0c94a92b"],[1,"#09698200"]]);
    c.save();
    for(let j=0;j<2;j++) {
      c.lineWidth=.85; c.strokeStyle="#245364";
      c.beginPath(); c.moveTo(119,0); c.lineTo(w/s/2-26,0); c.stroke();
      for(let x=208;x<w/s/2-20;x+=8){
        c.fillStyle="#347889";c.fillRect(x,-(x%32===0?4:2),1,x%32===0?8:4);
      }
      c.fillStyle="#6cdce6";
      c.beginPath();c.moveTo(182,0);c.lineTo(191,-4);c.lineTo(191,4);c.fill();
      c.rotate(Math.PI);
    }
    c.restore();
    ring(177,.8,"#285463");
    ticks(168,180,4,1,"#418498");
    ticks(166,180,9,1.3,"#90d7e5",15);
    ring(161,1,"#2b7286");
    c.save(); c.rotate(t*.08);
    for(let i=0;i<4;i++){
      ring(160,2.4,"#71d8ee",.06,.40);
      ring(159,5,"#105d78",.47,1.28);
      ring(157,.9,"#42b7ce",.47,1.28);
      ring(158,4,"#fdba70",1.33,1.39);
      c.rotate(tau/4);
    }
    c.restore();
    c.save();c.rotate(-t*.14);
    for(let i=0;i<3;i++) {
      ring(149,1,"#5bdaf3",.08,1.74);
      ring(145,3,"#26758a",.08,1.25);
      ring(145,2,"#72d5ed",1.43,1.73);
      c.rotate(tau/3);
    }
    c.restore();
    ring(138,2,"#113e53");
    ticks(129,108,8,2,"#398898");
    c.save();c.rotate(t*.11);
    for(let i=0;i<8;i++){
      ring(127,3,"#72eafd",0,.43);
      ring(127,1,"#4c94a0",.49,.72);
      c.rotate(tau/8);
    }
    c.restore();
    // Luminous segmented casing around the central assembly.
    radial(122,[[0,"#12485d"],[.75,"#08364e"],[.97,"#081729"],[1,"#07334b"]]);
    ring(119,1,"#5eb6c5");ring(114,3,"#21566e");
    c.save(); c.rotate(Math.PI/12);
    for(let i=0;i<12;i++){
      ring(100,20,"#0c5068",.033,.49);
      ring(100,17,"#147e93",.044,.48);
      ring(100,12,"#4bd9ea",.054,.47);
      ring(100,8,"#9efcff",.06,.464);
      ring(100,3,"#e7ffff",.062,.462);
      ring(89,1,"#b2ffff",.03,.49);
      c.rotate(tau/12);
    }
    c.restore();
    ring(82,5,"#071929");ring(80,1,"#5cd7ea");ticks(73,72,5,1.4,"#328898");
    radial(76,[[0,"#076c89"],[.7,"#0a384f"],[1,"#041726"]]);
    ring(69,.8,"#52b2c2");
    c.save();
    c.shadowColor="#36eefc"; c.shadowBlur=s*(9+level*15);
    for(let i=0;i<3;i++){
      ring(64,2.7,"#65e4ec",.23,1.33);
      c.rotate(tau/3);
    }
    c.lineJoin="round";
    function triangle(r, color, width, fill) {
      c.beginPath();
      for(let i=0;i<3;i++) c.lineTo(r*Math.sin(tau*i/3),r*Math.cos(tau*i/3));
      c.closePath(); c.lineWidth=width; c.strokeStyle=color;
      if(fill){c.fillStyle=fill;c.fill()}
      c.stroke();
    }
    triangle(56,"#8bf7ff",3,"#0f4e62");triangle(43,"#1eddea",5,"#a4ffff");
    triangle(36,"#bdffff",4,"#f1ffff");
    c.restore();
    c.globalAlpha=.35+Math.sin(t*2)*.08+level*.48;
    radial(146,[[0,"#b9ffffb8"],[.39,"#48f1ff8a"],[.74,"#23f4ff77"],[1,"#1dcbe000"]]);
    c.globalAlpha=1;
  }
  requestAnimationFrame(frame);
  return value=>target=Math.max(0,Math.min(1,value));
}
