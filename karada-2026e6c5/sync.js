/* からだノート claude.ai外版: window.claude.use("db") の代わり。
   記録は端末(localStorage)に即保存し、Google Apps Script の中継(relay.gs)経由で
   本人の Google ドライブのスプレッドシートへ送る。端末ごとの設定は不要(中継URLはビルド時に埋め込む)。 */
(function(){
const EP="";
const LK="kd.db",QK="kd.q2",PK="kd.pushedAll";
const load=(k,d)=>{try{const v=localStorage.getItem(k);return v?JSON.parse(v):d}catch(e){return d}};
const save=(k,v)=>{try{localStorage.setItem(k,JSON.stringify(v))}catch(e){}};
let store=load(LK,{}),queue=load(QK,[]);
const ON=/^https:\/\/script\.google\.com\//.test(EP);
const clone=o=>o==null?o:JSON.parse(JSON.stringify(o));
const listeners=[];
const cmp=(a,b)=>a>b?1:a<b?-1:0;
function snap(c,q){let a=Object.entries(store[c]||{}).map(([id,d])=>({id,d}));
 for(const[f,op,v]of q.w)a=a.filter(x=>op==="=="?x.d[f]===v:op==="!="?x.d[f]!==v:op==="in"?v.includes(x.d[f]):true);
 if(q.o){const[f,dir]=q.o;a.sort((x,y)=>cmp(x.d[f],y.d[f])*(dir==="desc"?-1:1))}
 if(q.l)a=a.slice(0,q.l);
 const docs=a.map(x=>({id:x.id,exists:true,data:()=>clone(x.d)}));
 return{size:docs.length,empty:!docs.length,docs,forEach:f=>docs.forEach(f)}}
function emit(c){listeners.filter(l=>l.c===c).forEach(l=>{try{l.cb(snap(c,l.q))}catch(e){console.error(e)}})}
function put(c,id,d){if(d==null){if(store[c])delete store[c][id]}else(store[c]=store[c]||{})[id]=d;save(LK,store)}
function enqueue(c,id){const k=c+"/"+id;queue=queue.filter(x=>x!==k);queue.push(k);save(QK,queue)}

/* 画面に浮く表示は出さない(ユーザー指定)。状態は document.documentElement.dataset.sync に残すだけ */
function ui(t,err){try{document.documentElement.dataset.sync=t?(err?"err:":"")+t:""}catch(e){}}
const status=()=>ui(queue.length?"同期待ち "+queue.length+"件":"");

let flushing=null;
function flush(){if(!ON||!queue.length)return Promise.resolve();if(flushing)return flushing;
 flushing=(async()=>{const ks=queue.slice(0,100);
  const body=ks.map(k=>{const i=k.indexOf("/"),c=k.slice(0,i),id=k.slice(i+1);return{c,id,d:(store[c]||{})[id]??null}});
  const r=await fetch(EP,{method:"POST",headers:{"Content-Type":"text/plain;charset=utf-8"},body:JSON.stringify(body)});
  if(!r.ok)throw new Error(""+r.status);
  queue=queue.filter(k=>!ks.includes(k));save(QK,queue)})()
  .then(()=>{flushing=null;status();if(queue.length)return flush()},e=>{flushing=null;ui("同期できませんでした(電波を確認)",true)});
 return flushing}
async function pull(){if(!ON)return;try{
 const r=await fetch(EP,{cache:"no-store"});if(!r.ok)return;const rows=await r.json();const changed=new Set(),seen=new Set();
 for(const x of rows){const k=x.c+"/"+x.id;seen.add(k);if(queue.includes(k))continue;
  const cur=(store[x.c]||{})[x.id];if(JSON.stringify(cur??null)!==JSON.stringify(x.d??null)){put(x.c,x.id,x.d);changed.add(x.c)}}
 // 中継に無い端末内の記録(同期が止まっていた間のもの)を送る
 if(!load(PK,false)){for(const c of Object.keys(store))for(const id of Object.keys(store[c]))if(!seen.has(c+"/"+id))enqueue(c,id);save(PK,true)}
 changed.forEach(emit)}catch(e){}}
function sync(){pull().then(()=>{status();return flush()})}

class Q{constructor(c,q){this.c=c;this.q=q||{w:[],o:null,l:0}}
 where(f,op,v){return new Q(this.c,{...this.q,w:[...this.q.w,[f,op,v]]})}
 orderBy(f,d){return new Q(this.c,{...this.q,o:[f,d||"asc"]})}
 limit(n){return new Q(this.c,{...this.q,l:n})}
 get(){return Promise.resolve(snap(this.c,this.q))}
 onSnapshot(cb){const l={c:this.c,q:this.q,cb};listeners.push(l);setTimeout(()=>cb(snap(this.c,this.q)));return()=>{const i=listeners.indexOf(l);if(i>=0)listeners.splice(i,1)}}
 doc(id){const c=this.c;id=id==null?Date.now().toString(36)+Math.random().toString(36).slice(2,6):String(id);
  const w=d=>{put(c,id,d);enqueue(c,id);emit(c);status();flush();return Promise.resolve()};
  return{id,get:()=>{const d=(store[c]||{})[id];return Promise.resolve({id,exists:d!==undefined,data:()=>clone(d)})},
   set:(o,opt)=>w(opt&&opt.merge?{...((store[c]||{})[id]||{}),...clone(o)}:clone(o)),
   update:o=>w({...((store[c]||{})[id]||{}),...clone(o)}),
   delete:()=>w(null)}}}
const db={collection:c=>new Q(c)};
window.claude=window.claude||{use:n=>Promise.resolve(n==="db"?db:null)};
window.__karadaSync={sync,flush};
const go=()=>{status();sync()};
if(document.readyState==="loading")document.addEventListener("DOMContentLoaded",go);else go();
document.addEventListener("visibilitychange",()=>{if(document.visibilityState==="visible")sync()});
addEventListener("online",()=>flush());
})();
