// Recognize a small set of presentation markers. Model output never becomes HTML.
const markers=/```[\s\S]*?```|`[^`\n]*`|\*\*|\\?(?:<|&lt;)(br[ \t]*\/?|\/?(?:sup|sub|small|b|strong|i|em))\\?(?:>|&gt;)/gi;
const elements={b:"strong",strong:"strong",i:"em",em:"em",small:"small",sup:"sup",sub:"sub"};

export function renderAnswer(target,text,streaming=false){
  // A delta can end halfway through a marker. Keep the original text at the caller.
  if(streaming)text=text.replace(/(?:\\?(?:<|&lt;)\/?[a-z]{0,6}[ \t]*\/?\\?(?:&g?t?)?|\\?&l?t?|(?<!\*)\*)$/i,"");
  const tokens=[...text.matchAll(markers)];
  if(!tokens.length){
    target.textContent=text;
    return;
  }
  target.replaceChildren();
  const stack=[{node:target}];
  let offset=0, newLine=true;
  function append(value){
    if(!value)return;
    stack.at(-1).node.append(value);
    if(value.trim()||value.includes("\n"))newLine=/\n\s*$/.test(value);
  }
  for(const token of tokens){
    append(text.slice(offset,token.index));
    offset=token.index+token[0].length;
    const tag=token[1]?.toLowerCase();
    const parent=stack.at(-1);
    if(tag?.startsWith("br")){
      parent.node.append(document.createElement("br"));
      newLine=true;
    }else if(token[0].startsWith("`")){
      append(token[0]);
    }else if(tag?.startsWith("/")||(!tag&&parent.tag==="**")){
      if(parent.tag===(tag?.slice(1)??"**"))stack.pop();
      else append(token[0]);
    }else if(!tag&&(/\s/.test(text[offset])||(!streaming&&!text.includes("**",offset)))){
      append(token[0]);
    }else if(stack.length<8){
      // Plotly subtitles use <br><sup>…</sup>. Keep inline exponents as superscripts.
      const caption=tag==="sup"&&newLine;
      const node=document.createElement(caption?"small":tag?elements[tag]:"strong");
      if(caption||tag==="small")node.className="answer-note";
      parent.node.append(node);
      stack.push({node,tag:tag??"**"});
    }else append(token[0]);
  }
  append(text.slice(offset));
}
