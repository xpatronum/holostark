'use strict';
const emblems = new Map([
  ['researcher','M16 4a10 10 0 1 0 .1 0M23 21l8 8M9 14h3l2-4 3 8 2-4h4'],
  ['architect','M18 3 4 11l14 8 14-8zM4 17l14 8 14-8M4 23l14 8 14-8'],
  ['engineer','m12 10-9 8 9 8m12-16 9 8-9 8M21 5l-6 26'],
  ['critic','M18 3 6 8v9q0 10 12 16 12-6 12-16V8zM12 17l4 4 8-8'],
  ['experimenter','M13 4h10M15 5v9L6 28q-1 3 2 3h20q3 0 2-3l-9-14V5M11 21h14m-9 5h.2M21 24h.2'],
  ['audio-evaluator','M3 16v5m5-9v12m5-17v22m5-26v30m5-23v16m5-14v11m5-8v6'],
  ['main','M18 3 32 11v14l-14 8-14-8V11zM18 9 26 14v8l-8 5-8-5v-8zM18 3v6m14 16-6-3M4 25l6-3'],
]);
function portrait(key) {
  return '<svg class="portrait" viewBox="0 0 56 62" fill="none" aria-hidden="true">'+
    '<path d="M28 1 54 16v30L28 61 2 46V16Z" stroke="currentColor" stroke-opacity=".4" fill="currentColor" fill-opacity=".08"/>'+
    '<path d="m3 24 0-8 6-3m44 25v8l-6 3M22 5l6-4 6 4m-12 52 6 4 6-4" stroke="currentColor" stroke-width="1.7"/>'+
    '<path transform="translate(10 13)" d="'+(emblems.get(key)||emblems.get('main'))+'" stroke="currentColor" stroke-width="1.95" stroke-linejoin="round" stroke-linecap="round"/></svg>';
}

function reactor() {
  const tau=Math.PI/180;
  const point=(r,a)=>[r*Math.cos(tau*a),r*Math.sin(tau*a)].map(x=>x.toFixed(2)).join(' ');
  function arc(radius,a,length,width,color,opacity=1){
    return '<path d="M'+point(radius,a)+' A '+radius+' '+radius+' 0 '+(length>180?1:0)+' 1 '+point(radius,a+length)+'" stroke="'+color+'" stroke-width="'+width+'" opacity="'+opacity+'"/>';
  }
  function ticks(radius,n,length,w,color,opacity=1,tilt=0) {
    let path='';
    for(let i=0;i<n;i++)path+='M'+point(radius,i*360/n)+'L'+point(radius-length,i*360/n+tilt);
    return '<path d="'+path+'" stroke="'+color+'" stroke-width="'+w+'" opacity="'+opacity+'"/>';
  }
  function rings(radii,stroke,opacity=1){
    return radii.map(radius=>'<circle r="'+radius+'" stroke="'+stroke+'" stroke-opacity="'+opacity+'" stroke-width=".8"/>').join('');
  }
  const ice='#90f6ff', cyan='#26daff', blue='#138fc5', gold='#ffbd68';
  let s='<svg viewBox="-200 -200 400 400" fill="none" aria-hidden="true">'+
    '<defs><radialGradient id="plasma"><stop stop-color="#fff"/><stop offset=".23" stop-color="#c5fbff"/><stop offset=".47" stop-color="#4defff"/><stop offset=".62" stop-color="#09bcff"/><stop offset=".83" stop-color="#02467e"/><stop offset="1" stop-color="#062337"/></radialGradient>'+
    '<radialGradient id="aura"><stop stop-color="#228bff" stop-opacity=".85"/><stop offset=".52" stop-color="#0bb9ff" stop-opacity=".27"/><stop offset="1" stop-color="#008edc" stop-opacity="0"/></radialGradient>'+
    '<filter id="glow" x="-60%" y="-60%" width="220%" height="220%"><feGaussianBlur stdDeviation="3" result="blur"/><feMerge><feMergeNode in="blur"/><feMergeNode in="SourceGraphic"/></feMerge></filter></defs>'+
    '<circle r="197" fill="url(#aura)"/>';
  s+=rings([178,160,139,112],blue,.45)+ticks(186,72,5,1,cyan,.46)+ticks(188,12,10,1.4,ice,.9);
  for(let i=0;i<4;i++){
    s+=arc(178,i*90+8,26,2,cyan,.75)+arc(178,i*90+36,12,2,blue,.7);
    s+=arc(168,i*90+36,19,3,cyan,.4)+arc(168,i*90+61,9,3,gold,.9);
  }
  s+='<g class="spin">'+ticks(156,180,6,1.7,cyan,.62)+ticks(157,36,9,2,ice,.95);
  for(let i=0;i<12;i++){
    s+=arc(143,i*30+2,i%3===0?23:9,2,i%3===0?gold:blue,.85);
    s+=arc(134,i*30+1,28,5,blue,.22);
  }
  s+='</g><g class="spin reverse">';
  for(let i=0;i<6;i++){
    s+=arc(124,60*i+2,46,6,blue,.45)+arc(124,60*i+2,31,3,cyan,.94)+arc(124,60*i+50,4,5,ice,.9);
    s+=arc(116,60*i+25,31,1,ice,.86);
  }
  s+='</g>'+rings([107,100,74,68],cyan,.86)+ticks(105,144,3,.9,ice,.7);
  for(let i=0;i<10;i++){
    const a=36*i;
    s+='<g transform="rotate('+a+')"><path d="M-21 -94H21L15 -77H-15Z" fill="#00263f" stroke="#39cfff" stroke-opacity=".88"/>';
    for(let j=-2;j<=2;j++)s+='<path d="M'+j*7+' -91L'+j*5.6+' -80" stroke="#76edff" stroke-width="3.8" opacity=".8"/>';
    s+='</g>';
  }
  s+='<g filter="url(#glow)">'+rings([70,59],ice)+ticks(66,72,4,1.5,cyan)+
    '<circle r="55" fill="url(#plasma)" stroke="#e8ffff" stroke-width="2.3"/>'+
    '<path d="M-41 -24H41L0 47Z" stroke="#e5ffff" stroke-width="4" stroke-linejoin="round"/>'+
    '<circle r="17" fill="#fff" opacity=".89"/></g></svg>';
  return s;
}

function traces() {
  const link='M0 53H58L119 115H150M0 196H132M0 339H58L119 277H150';
  let result='<svg viewBox="0 0 640 392" preserveAspectRatio="none" aria-hidden="true">';
  for (const flip of ['', 'translate(640 0) scale(-1 1)']) {
    result+='<g transform="'+flip+'"><path stroke="#166486" fill="none" d="'+link+'"/>'+
      '<path stroke="#48deff" stroke-dasharray="4 60" fill="none" d="'+link+'" class="trace"/>';
    for(const [x,y] of [[5,53],[5,196],[5,339],[58,53],[58,339],[146,115],[146,277],[132,196]]){
      result+='<circle cx="'+x+'" cy="'+y+'" r="3" fill="#55deff" stroke="#103e55"/>';
    }
    result+='</g>';
  }
  return result+'</svg>';
}
