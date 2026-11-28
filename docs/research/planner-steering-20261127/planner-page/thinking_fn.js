  function thinking(c){
    var th=c.th||"", all=(c.lab&&c.lab.segs)||[], box=h("div",{cls:"annot"});
    function part(cat,note,text){
      var d=h("div",{cls:"sg k-"+cat});
      if(cat!=="none")d.appendChild(h("span",{cls:"lb"},[CATNAME[cat]||cat,h("span",{text:note?": "+note:""})]));
      d.appendChild(document.createTextNode(text));
      box.appendChild(d);
    }
    var bychar=all.filter(function(sg){return sg.c0!=null;});
    if(bychar.length){  // the audit's labels: character ranges, with unlabelled text between them
      var at=0;
      bychar.sort(function(a,b){return a.c0-b.c0;}).forEach(function(sg){
        if(sg.c0>at&&th.slice(at,sg.c0).trim())part("none","",th.slice(at,sg.c0));
        var from=Math.max(sg.c0,at); if(sg.c1>from)part(sg.cat,sg.note,th.slice(from,sg.c1));
        at=Math.max(at,sg.c1);
      });
      if(at<th.length&&th.slice(at).trim())part("none","",th.slice(at));
      return box;
    }
    var bylines=all.filter(function(sg){return sg.l0!=null;});
    if(!bylines.length)return pre(th||"(no thinking)");
    var lines=th.split(NL);
    bylines.forEach(function(sg){part(sg.cat,sg.note,lines.slice(sg.l0-1,sg.l1).join(NL));});
    return box;
  }
