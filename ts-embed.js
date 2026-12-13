/* ts-embed.js: put this file in the ROOT of the marcitech.is-a.dev base repo, then load it from each site (one line, or from a shared file):
     <script src="/ts-embed.js"></script>
   It does nothing unless the page is opened inside Trendslope. Inside Trendslope it
   1) says hello (with the page it is on), so Trendslope knows this site can cooperate and can keep its address on that page,
   2) leaves room at the top of the page for Trendslope's banner (Trendslope sends how much), and
   3) reports how far the page has scrolled, so the banner can slide away with it, and
   4) scrolls the page back to the top when Trendslope's Top button is tapped, and
   5) reports the cards (tiles) you scroll to, so Trendslope's arcade score can count them (+75 each, once per visit).
   The page keeps scrolling by itself inside its frame, so its own sticky bars, popups and fixed buttons all keep working normally. */
(()=>{
if(window.parent===window)return;
const ALLOWED=['https://www.trendslope.com','https://trendslope.com','https://marcitech.is-a.dev'];
let po='';try{po=(location.ancestorOrigins&&location.ancestorOrigins[0])||new URL(document.referrer).origin}catch{}
if(!ALLOWED.includes(po))return;
const de=document.documentElement,post=m=>{try{parent.postMessage(Object.assign({tsEmbed:1},m),po)}catch{}};
de.classList.add('ts-embedded');
const hi=()=>post({type:'hello',path:location.pathname});   // the path lets Trendslope keep its address on the page this site is showing, so a refresh stays on it (e.g. #/sports/nhl.html)
hi();

// scroll position -> Trendslope. Read every frame while the page is moving (iOS can delay scroll events), send only when it changed.
let lastY=-1,run=0,still=0;
const y=()=>Math.max(0,Math.round(window.scrollY||de.scrollTop||(document.body&&document.body.scrollTop)||0));
const loop=()=>{const v=y();if(v!==lastY){lastY=v;still=0;post({type:'scroll',y:v})}else if(++still>12){run=0;return}requestAnimationFrame(loop)};
addEventListener('scroll',()=>{if(!run){run=1;still=0;requestAnimationFrame(loop)}},{passive:true});
addEventListener('pageshow',()=>{lastY=-1;hi()});

// room for Trendslope's banner, which sits over the top of the frame
addEventListener('message',e=>{
 if(e.origin!==po||e.source!==parent)return;const m=e.data;if(!m||m.tsEmbed!==1)return;
 if(m.type==='pad'){
  if(m.fill&&document.body){   // a flat strip in the site's own background colour instead of padding, so the banner's slanted edge shows exactly that colour (not the page's top glow)
   let sp=document.getElementById('tsSpacer');if(!sp){sp=document.createElement('div');sp.id='tsSpacer';sp.setAttribute('aria-hidden','true');document.body.insertBefore(sp,document.body.firstChild)}
   sp.style.cssText='height:'+(m.px||0)+'px;background:'+m.fill+';margin:0;padding:0;border:0;pointer-events:none';
  }else{
  const tg=m.onBody?document.body:de;if(!tg)return;
  if(tg._tsBase===undefined)tg._tsBase=parseFloat(getComputedStyle(tg).paddingTop)||0;
  tg.style.paddingTop=(tg._tsBase+(m.px||0))+'px';}
  lastY=-1;if(!run){run=1;still=0;requestAnimationFrame(loop)}   // re-send the scroll position after the padding changes
 }
 else if(m.type==='top'){try{scrollTo({top:0,behavior:'smooth'})}catch{scrollTo(0,0)}}   // Trendslope's Top button
});

// tile views -> Trendslope's arcade score. A tile is a card (.card, or the diet planner's .day-card) that stays on screen for half a second. Each one is reported once, as the site
// plus a short hash of the card's text (so it is still the same tile after the page redraws it), and Trendslope counts it once per visit. Nothing is sent outside Trendslope.
{const SEL='.card,.day-card',site=location.pathname.split('/')[1]||'home',seen=new Set(),batch=[];let bt=0,st=0;
 const hash=s=>{let h=5381;for(let i=0;i<s.length;i++)h=((h<<5)+h+s.charCodeAt(i))|0;return (h>>>0).toString(36)};
 const flush=()=>{bt=0;if(batch.length)post({type:'view',ids:batch.splice(0,20)});if(batch.length)bt=setTimeout(flush,300)};
 const io='IntersectionObserver'in window?new IntersectionObserver(es=>es.forEach(e=>{const el=e.target;
  if(e.isIntersecting){if(!el._tsT)el._tsT=setTimeout(()=>{el._tsT=0;const t=(el.innerText||'').replace(/\s+/g,' ').trim().slice(0,200);if(!t)return;const id=site+':'+hash(t);if(seen.has(id))return;seen.add(id);batch.push(id);if(!bt)bt=setTimeout(flush,300)},500)}
  else if(el._tsT){clearTimeout(el._tsT);el._tsT=0}}),{threshold:.3}):null;
 const scan=()=>{if(!io)return;document.querySelectorAll(SEL).forEach(el=>{if(!el._tsO){el._tsO=1;io.observe(el)}})};
 const later=()=>{clearTimeout(st);st=setTimeout(scan,300)};
 later();addEventListener('load',later);try{new MutationObserver(later).observe(document.documentElement,{childList:true,subtree:true})}catch{}}
})();
