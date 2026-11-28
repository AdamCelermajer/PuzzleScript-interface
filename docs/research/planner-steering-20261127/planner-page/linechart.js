  // graph: x = turn, y = thinking tokens; below it, on its own axis, the running total
  function lineChart(box,calls,o){
    var W=1000,H=580,L=64,R=20,T=34,MB=360,CT=420,CB=534,max=25000,n=calls.length;
    var svg=s("svg",{viewBox:"0 0 "+W+" "+H,role:"img","aria-label":o.aria},box);
    function x(i){return n===1?L:L+i/(n-1)*(W-L-R);}
    function y(v){return T+(1-Math.min(v,max)/max)*(MB-T);}
    var cum=[],run=0; calls.forEach(function(c){run+=c.r||0;cum.push(run);});
    var tot=run||1, nice=[10000,20000,25000,50000,100000,200000,250000,500000,1000000].filter(function(v){return v>=tot;})[0]||tot;
    function y2(v){return CB-(v/nice)*(CB-CT);}
    function kfmt(v){return v===0?"0":v>=1000?(Math.round(v/100)/10).toLocaleString("en-US")+"k":String(v);}
    if(o.levels){
      var start=0;
      for(var i=1;i<=n;i++){
        if(i===n||calls[i].l!==calls[start].l){
          var lv=calls[start].l, x0=start===0?L:(x(start-1)+x(start))/2, x1=i===n?W-R:(x(i-1)+x(i))/2;
          if(lv%2===0){s("rect",{x:x0,y:T,width:x1-x0,height:MB-T,style:"fill:var(--paper)"},svg);s("rect",{x:x0,y:CT,width:x1-x0,height:CB-CT,style:"fill:var(--paper)"},svg);}
          if(lv<=o.levels)s("text",{x:x0+6,y:T-10,class:"t-band"},svg).textContent="Level "+lv;
          start=i;
        }
      }
    }
    [0,5000,10000,15000,20000,25000].forEach(function(v){
      s("line",{x1:L,x2:W-R,y1:y(v),y2:y(v),style:"stroke:var(--rule)","stroke-width":1},svg);
      s("text",{x:L-10,y:y(v)+4,"text-anchor":"end",class:"t-ax"},svg).textContent=v===0?"0":(v/1000)+"k";
    });
    var ym=(T+MB)/2; s("text",{x:14,y:ym,"text-anchor":"middle",class:"t-ax",transform:"rotate(-90 14 "+ym+")"},svg).textContent="Thinking per turn";
    var step=o.xstep||[1,2,5,10,20,25,50,100,200].filter(function(s){return n/s<=16;})[0]||200;
    calls.forEach(function(c,i){
      if(i===0||c.i%step===0||(i===n-1&&c.i%step>step*0.3)){
        s("line",{x1:x(i),x2:x(i),y1:MB,y2:MB+4,style:"stroke:var(--faint)","stroke-width":1},svg);
        s("text",{x:x(i),y:MB+18,"text-anchor":"middle",class:"t-ax"},svg).textContent=c.i;
      }
    });
    s("text",{x:(L+W-R)/2,y:H-8,"text-anchor":"middle",class:"t-ax"},svg).textContent=o.xtitle;
    if(o.limit){
      s("line",{x1:L,x2:W-R,y1:y(o.limit),y2:y(o.limit),style:"stroke:var(--hot)","stroke-width":1.2,"stroke-dasharray":"5 5"},svg);
      s("text",{x:W-R-4,y:y(o.limit)-6,"text-anchor":"end",class:"t-sub"},svg).textContent="15k limit";
    }
    var pts=calls.map(function(c,i){return x(i).toFixed(1)+","+y(c.r||0).toFixed(1);});
    s("polygon",{points:x(0)+","+y(0)+" "+pts.join(" ")+" "+x(n-1)+","+y(0),style:"fill:var(--accent);fill-opacity:.08"},svg);
    s("polyline",{points:pts.join(" "),style:"fill:none;stroke:var(--accent)","stroke-width":1,"stroke-linejoin":"round"},svg);
    calls.forEach(function(c,i){
      if(!(c.lab&&(c.r||0)>=3000))return;
      var y0=y(0), total=y(0)-y(c.r), bw=5;
      CATS.forEach(function(k){var v=c.lab.share[k[0]]; if(!(v>0))return; var hg=total*v;
        s("rect",{x:x(i)-bw/2,y:y0-hg,width:bw,height:Math.max(hg-1,0.5),style:"fill:var(--c-"+k[0]+")"},svg); y0-=hg;});
    });
    calls.forEach(function(c,i){
      if(!o.big(c))return;
      s("circle",{cx:x(i),cy:y(c.r),r:4,style:"fill:var(--hot);stroke:var(--surface)","stroke-width":2},svg);
      var lab=o.label&&o.label(c);
      if(lab){var right=x(i)<W*0.7, tx=x(i)+(right?9:-9);
        s("text",{x:tx,y:y(c.r)+4,"text-anchor":right?"start":"end",class:"t-lab"},svg).textContent=lab[0];
        if(lab[1])s("text",{x:tx,y:y(c.r)+19,"text-anchor":right?"start":"end",class:"t-sub"},svg).textContent=lab[1];}
    });
    calls.forEach(function(c,i){ if(c.files&&c.files.length)s("rect",{x:x(i)-3.5,y:MB-10,width:7,height:7,rx:1,style:"fill:var(--ink);stroke:var(--surface)","stroke-width":1.5},svg); });
    // the running total, on its own axis
    s("text",{x:L,y:CT-12,class:"t-lab"},svg).textContent="Thinking so far";
    [0,nice/2,nice].forEach(function(v){
      s("line",{x1:L,x2:W-R,y1:y2(v),y2:y2(v),style:"stroke:var(--rule)","stroke-width":1},svg);
      s("text",{x:L-10,y:y2(v)+4,"text-anchor":"end",class:"t-ax"},svg).textContent=kfmt(v);
    });
    var cpts=cum.map(function(v,i){return x(i).toFixed(1)+","+y2(v).toFixed(1);});
    s("polyline",{points:cpts.join(" "),style:"fill:none;stroke:var(--ink)","stroke-width":1.5,"stroke-linejoin":"round"},svg);
    s("circle",{cx:x(n-1),cy:y2(tot),r:3.5,style:"fill:var(--ink)"},svg);
    s("text",{x:x(n-1)-8,y:y2(tot)-8,"text-anchor":"end",class:"t-lab"},svg).textContent=tot.toLocaleString("en-US")+" in all";
    var cross=s("line",{x1:0,x2:0,y1:T,y2:CB,style:"stroke:var(--ink);stroke-opacity:.3","stroke-width":1,visibility:"hidden"},svg);
    var dot=s("circle",{r:4,style:"fill:var(--surface);stroke:var(--ink)","stroke-width":1.5,visibility:"hidden"},svg);
    var dot2=s("circle",{r:4,style:"fill:var(--surface);stroke:var(--ink)","stroke-width":1.5,visibility:"hidden"},svg);
    var tip=h("div",{cls:"tip",hidden:""});box.appendChild(tip);
    function nearest(ev){var pt=svg.createSVGPoint();pt.x=ev.clientX;pt.y=ev.clientY;var p=pt.matrixTransform(svg.getScreenCTM().inverse());return Math.max(0,Math.min(n-1,Math.round((p.x-L)/(W-L-R)*(n-1))));}
    svg.addEventListener("pointermove",function(ev){
      var i=nearest(ev),c=calls[i];
      cross.setAttribute("x1",x(i));cross.setAttribute("x2",x(i));cross.setAttribute("visibility","visible");
      dot.setAttribute("cx",x(i));dot.setAttribute("cy",y(c.r||0));dot.setAttribute("visibility","visible");
      dot2.setAttribute("cx",x(i));dot2.setAttribute("cy",y2(cum[i]));dot2.setAttribute("visibility","visible");
      tip.textContent="";tip.appendChild(h("b",{text:fmt(c.r)+" tokens"}));tip.appendChild(h("span",{text:o.tip(c)}));
      tip.appendChild(h("span",{text:fmt(cum[i])+" thinking tokens so far"}));
      if(c.lab&&(c.r||0)>=3000)tip.appendChild(h("span",{text:shareText(c.lab.share)}));
      if(c.files&&c.files.length)tip.appendChild(h("span",{text:c.files.map(function(f){return (f.kind==="write"?"wrote ":"edited ")+f.path+" (+"+f.plus+" −"+f.minus+")";}).join(", ")}));
      tip.hidden=false;
      var br=box.getBoundingClientRect(), left=ev.clientX-br.left+box.scrollLeft+14;
      if(left+tip.offsetWidth>box.scrollWidth-4)left=ev.clientX-br.left+box.scrollLeft-tip.offsetWidth-14;
      var top=ev.clientY-br.top-10; if(top+tip.offsetHeight>box.offsetHeight)top=box.offsetHeight-tip.offsetHeight;
      tip.style.transform="translate("+left+"px,"+top+"px)";
    });
    svg.addEventListener("pointerleave",function(){cross.setAttribute("visibility","hidden");dot.setAttribute("visibility","hidden");dot2.setAttribute("visibility","hidden");tip.hidden=true;});
    svg.addEventListener("click",function(ev){jump(o.key(calls[nearest(ev)]));});
  }
