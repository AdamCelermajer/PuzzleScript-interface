  // The whole request behind one answer, as the model got it (as the workbench's "model call"):
  // one text, the new part of this request highlighted, page labels in grey.
  function tag(t){return h("span",{cls:"rq-tag",text:t});}
  function requestBlock(file,i){
    var det=h("details",{cls:"rq"},[h("summary",{text:"model call"})]), filled=false;
    det.addEventListener("toggle",function(){
      if(!det.open||filled)return; filled=true;
      var wait=h("p",{cls:"sub",text:"Loading the request…"}); det.appendChild(wait);
      loadCtx(file).then(function(d){
        det.removeChild(wait);
        var msgs=fullMsgs(d,i), base=(d.calls[i]||{}).base||0, p=d.params||{}, first=base===0;
        var sys=msgs.length&&msgs[0].r==="system"?msgs[0].c:"", start=sys?1:0;
        var note=h("p",{cls:"rq-note"});
        note.appendChild(document.createTextNode("Request "+i+", as one text: "));
        note.appendChild(h("span",{cls:"rq-new-sample",text:"highlighted"}));
        note.appendChild(document.createTextNode(" = new in this request, the rest was already sent before. "));
        note.appendChild(tag("grey tags"));
        note.appendChild(document.createTextNode(" are labels of this page, not sent; everything else is exactly what was sent. "+msgs.length+" messages; model "+(p.model||"?")+", max_tokens "+(p.max_tokens||"–")+"."));
        det.appendChild(note);
        var box=h("div",{cls:"rq-box"});
        var sd=h("details",{cls:"rq-sys"+(first?" rq-new":"")},[h("summary",{},[tag("system prompt")," "+sys.length.toLocaleString("en-US")+" characters, "+(first?"first request":"as in the previous request")+" ",tag("tools")," "+(p.tools||[]).join(", ")])]);
        if(sys.length<=1500)sd.open=true;
        sd.appendChild(document.createTextNode(sys));
        box.appendChild(sd);
        var firstNew=null;
        for(var k=start;k<msgs.length;k++){
          var m=msgs[k], isNew=first||k>=base;
          var md=h("div",{cls:"rq-msg"+(isNew?" rq-new":"")});
          md.appendChild(h("div",{cls:"rq-head"},[tag("message "+(k+1)+" · role: "+m.r)]));
          if(m.th)md.appendChild(h("div",{},[tag("the model's earlier thinking")," ",h("span",{cls:"rq-think",text:m.th})]));
          if(m.c)md.appendChild(h("div",{},m.r==="tool"?[tag("tool result")," "+m.c]:[m.c]));
          (m.tc||[]).forEach(function(t){md.appendChild(h("div",{},[tag("tool call")," "+t.n+" "+t.a]));});
          if(isNew&&!firstNew)firstNew=md;
          box.appendChild(md);
        }
        det.appendChild(box);
        if(firstNew)setTimeout(function(){box.scrollTop=Math.max(0,firstNew.offsetTop-box.offsetTop-8);},0);
      }).catch(function(){wait.textContent="The request did not load. Close and open again to retry.";filled=false;});
    });
    return det;
  }
