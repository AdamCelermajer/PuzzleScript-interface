  // OpenCode runs (5 Nov without the tool; 26 Nov with the planner): the same view
  function setFilter(l,prefix){
    prefix=prefix||"r1";
    document.querySelectorAll("#"+prefix+"-filters button").forEach(function(b){b.setAttribute("aria-pressed",String(Number(b.dataset.l)===l));});
    document.querySelectorAll("#"+prefix+"-flow [data-lvl]").forEach(function(e){e.hidden=l!==0&&Number(e.dataset.lvl)!==l;});
  }
  function toolSummary(c){
    if(!c.tools.length)return c.re?c.re.replace(/\s+/g," ").slice(0,120):"";
    return c.tools.map(function(t){var f=(t.in||"").split("\n")[0];return t.t+(f?" "+f.slice(0,80):"");}).join(", ");
  }
  function openCodeRun(cfg){
    var P=cfg.prefix;
    fetch(cfg.data).then(function(r){return r.json();}).then(function(d){
      var calls=d.calls, total=calls.reduce(function(a,c){return a+c.r;},0);
      cfg.result(d,calls,total);
      var big=function(c){return c.r>=10000;};
      lineChart(document.getElementById(P+"-chart"),calls,{aria:cfg.aria,levels:d.win_levels,xstep:cfg.xstep,xtitle:"Turn (model call, in order)",big:big,
        label:function(c){return (cfg.labels||{})[c.i]||null;},key:function(c){return P+":"+c.i;},
        tip:function(c){return "Turn "+c.i+", move "+c.m+(c.l<=d.win_levels?", level "+c.l:", after the game");}});
      var f=document.getElementById(P+"-filters"), seen={};
      calls.forEach(function(c){seen[c.l]=1;});
      [0].concat(Object.keys(seen).map(Number).filter(function(l){return l<=d.win_levels;})).forEach(function(l){
        var b=h("button",{type:"button","data-l":String(l),"aria-pressed":String(l===0),text:l===0?"All levels":"Level "+l});
        b.addEventListener("click",function(){setFilter(l,P);});f.appendChild(b);
      });
      var flow=document.getElementById(P+"-flow");flow.textContent="";
      flow.appendChild(header(["Turn","Move","What it did"]));
      var o={big:big,sub:function(c){return String(c.m);},summary:toolSummary,
        fill:function(body,c){
          body.appendChild(requestBlock(cfg.ctx,c.i));
          workBlock(body,c);
          body.appendChild(blk("Thinking, "+fmt(c.r)+" tokens",thinking(c)));
          if(c.re)body.appendChild(blk("Text reply",pre(c.re)));
          if(c.tools.length){
            var box=h("div",{cls:"blk"},[h("h4",{text:"Tool calls"})]);
            c.tools.forEach(function(t){
              var dd=h("details",{cls:"tool"+(t.t==="check"||t.t==="plan"?" planner":"")},[h("summary",{text:t.t+" "+(t.in||"").split("\n")[0].slice(0,150)})]);
              dd.appendChild(h("pre",{text:"input\n"+t.in})); dd.appendChild(h("pre",{text:"output\n"+(t.out||"(none)")}));
              if(t.t==="check"||t.t==="plan")dd.open=true;
              box.appendChild(dd);
            });
            body.appendChild(box);
          }
        }};
      var lv=null;
      calls.forEach(function(c){
        if(c.l!==lv){lv=c.l;
          var sub=calls.filter(function(x){return x.l===lv;}), tok=sub.reduce(function(a,x){return a+x.r;},0);
          var hd=h("div",{cls:"lvl"},[lv>d.win_levels?"After the last level":"Level "+lv,h("span",{text:fmt(sub.length)+" turns, "+fmt(tok)+" thinking tokens"})]);
          hd.dataset.lvl=lv;flow.appendChild(hd);}
        var el=row(P+":"+c.i,c,o);el.dataset.lvl=c.l;flow.appendChild(el);
      });
      if(cfg.open&&rows[P+":"+cfg.open])rows[P+":"+cfg.open].toggle(true);
    }).catch(function(){document.getElementById(P+"-flow").textContent="The run data did not load. Reload the page to try again.";});
  }
  openCodeRun({prefix:"r1",data:"run1.json",ctx:"ctx1.json",xstep:50,open:229,aria:"Thinking tokens per turn over the 5 November run",
    labels:{107:["14,030, turn 107","start of level 3"],229:["23,528, turn 229","hand search at the start of level 4"],234:["12,315, turn 234","after its own solver said “no solution”"]},
    result:function(d,calls,total){
      var res=document.getElementById("r1-res"); res.textContent="";
      res.appendChild(document.createTextNode("All "+d.win_levels+" levels in "+d.moves+" moves, "+fmt(calls.length)+" model calls, "+fmt(total)+" thinking tokens. Longest turn: "));
      var j=h("button",{cls:"jump",type:"button",text:"turn 229"});j.addEventListener("click",function(){jump("r1:229");});res.appendChild(j);
    }});
  openCodeRun({prefix:"r3",data:"run3.json",ctx:"ctx3.json",xstep:10,aria:"Thinking tokens per turn in the OpenCode run with the planner",
    result:function(d,calls,total){
      var max=calls.reduce(function(a,c){return Math.max(a,c.r);},0);
      var planner=calls.reduce(function(a,c){return a+c.tools.filter(function(t){return t.t==="check"||t.t==="plan";}).length;},0);
      document.getElementById("r3-res").textContent=(d.finished?"Finished: ":"Still running; snapshot of "+d.snapshot+": ")+d.levels+" levels in "+d.moves+" moves, "+
        fmt(calls.length)+" model calls, "+fmt(total)+" thinking tokens (longest turn "+fmt(max)+"), "+planner+" check or plan calls, $"+d.cost.toFixed(2)+".";
    }});
