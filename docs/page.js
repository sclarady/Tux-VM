document.querySelectorAll(".cmd button").forEach(function(b){b.addEventListener("click",function(){
  var c=b.parentNode.querySelector("code"),say=function(t){b.textContent=t;setTimeout(function(){b.textContent="Copy"},1800)};
  var pick=function(){getSelection().selectAllChildren(c);say("Selected")};
  if(navigator.clipboard)navigator.clipboard.writeText(c.textContent).then(function(){say("Copied")},pick);else pick();
})});
var names={windows:"Windows 11 running in a Tux VM window",mint:"Linux Mint 27 running in a Tux VM window",main:"The Tux VM window, listing a Linux Mint machine and a Windows 11 machine"},shot=document.getElementById("shot"),picks=document.querySelectorAll(".pick button");
picks.forEach(function(b){b.addEventListener("click",function(){
  shot.src="assets/"+b.dataset.s+".png";shot.alt=names[b.dataset.s];
  picks.forEach(function(p){p.setAttribute("aria-pressed",String(p===b))});
})});
