/* からだノート claude.ai外版: window.claude.use("db") の代わり。
   記録は端末(localStorage)に即保存し、GitHub の非公開リポジトリ denkingon/karada-data へ <collection>/<id>.json で同期する。
   トークン(fine-grained PAT, karada-data の Contents 読み書きのみ)は端末に保存。 */
(function(){
const REPO="denkingon/karada-data",API="https://api.github.com/repos/"+REPO;
const LK="kd.db",TK="kd.tok",SK="kd.sha",QK="kd.q";
const load=(k,d)=>{try{const v=localStorage.getItem(k);return v?JSON.parse(v):d}catch(e){return d}};
const save=(k,v)=>{try{localStorage.setItem(k,JSON.stringify(v))}catch(e){}};
let store=load(LK,{}),shas=load(SK,{}),queue=load(QK,[]),tok=null;
try{tok=localStorage.getItem(TK)}catch(e){}
const clone=o=>o==null?o:JSON.parse(JSON.stringify(o));
const listeners=[];
function cmp(a,b){return a>b?1:a<b?-1:0}
function snap(c,q){let a=Object.entries(store[c]||{}).map(([id,d])=>({id,d}));
 for(const[f,op,v]of q.w)a=a.filter(x=>op==="=="?x.d[f]===v:op==="!="?x.d[f]!==v:op==="in"?v.includes(x.d[f]):true);
 if(q.o){const[f,dir]=q.o;a.sort((x,y)=>cmp(x.d[f],y.d[f])*(dir==="desc"?-1:1))}
 if(q.l)a=a.slice(0,q.l);
 const docs=a.map(x=>({id:x.id,exists:true,data:()=>clone(x.d)}));
 return{size:docs.length,empty:!docs.length,docs,forEach:f=>docs.forEach(f)}}
function emit(c){listeners.filter(l=>l.c===c).forEach(l=>{try{l.cb(snap(c,l.q))}catch(e){console.error(e)}})}
function put(c,id,d){if(d===undefined){if(store[c])delete store[c][id]}else(store[c]=store[c]||{})[id]=d;save(LK,store)}
function enqueue(c,id){const k=c+"/"+id;queue=queue.filter(x=>x!==k);queue.push(k);save(QK,queue)}

// ---- 表示(同期の状態) ----
let pill;function ui(state,text){if(!pill){pill=document.createElement("button");pill.type="button";
 pill.style.cssText="position:fixed;z-index:2147483000;left:max(8px,env(safe-area-inset-left));bottom:max(8px,env(safe-area-inset-bottom));font:600 12px/1 system-ui,sans-serif;padding:7px 10px;border-radius:999px;border:0;color:#fff;box-shadow:0 2px 8px #0004";
 pill.onclick=setup;(document.body||document.documentElement).appendChild(pill)}
 pill.hidden=state==="ok";pill.textContent=text;pill.style.background=state==="err"?"#c0392b":state==="busy"?"#1d4a5a":"#ff2e7e"}
function status(){if(!tok)return ui("none","記録の同期: 未設定(タップ)");if(queue.length)return ui("busy","同期待ち "+queue.length+"件");ui("ok","")}
async function setup(){const t=prompt(tok?"GitHubトークンを貼り直す(空で解除)":"GitHubのトークンを貼り付けてください(karada-data 用)",""+(tok?"":""));
 if(t===null)return;const v=t.trim();
 if(!v){tok=null;try{localStorage.removeItem(TK)}catch(e){}return status()}
 const r=await fetch(API,{headers:{Authorization:"Bearer "+v,Accept:"application/vnd.github+json"},cache:"no-store"}).catch(()=>null);
 if(!r||!r.ok){alert(!r?"通信できませんでした":r.status===401?"トークンが無効です。コピーし直して貼ってください。":r.status===404?"このトークンは karada-data を見る権限がありません。\nトークンの設定で Repository access を「Only select repositories」にして karada-data を選び、Permissions の Contents を「Read and write」にしてください。":"karada-data を開けません("+r.status+")");return}
 tok=v;try{localStorage.setItem(TK,v)}catch(e){}status();sync()}

// ---- GitHub ----
const H=()=>({Authorization:"Bearer "+tok,Accept:"application/vnd.github+json"});
const b64=s=>{const u=new TextEncoder().encode(s);let x="";for(let i=0;i<u.length;i+=0x8000)x+=String.fromCharCode.apply(null,u.subarray(i,i+0x8000));return btoa(x)};
async function pushOne(k){const[c,id]=k.split("/");const d=(store[c]||{})[id];const path=API+"/contents/"+c+"/"+encodeURIComponent(id)+".json";
 for(let t=0;t<2;t++){
  if(d===undefined){if(!shas[k])return true;const r=await fetch(path,{method:"DELETE",headers:H(),body:JSON.stringify({message:"delete "+k,sha:shas[k]})});
   if(r.ok||r.status===404){delete shas[k];save(SK,shas);return true}}
  else{const body={message:(c==="workouts"?"workout ":c+" ")+id,content:b64(JSON.stringify(d,null,2)+"\n")};if(shas[k])body.sha=shas[k];
   const r=await fetch(path,{method:"PUT",headers:H(),body:JSON.stringify(body)});
   if(r.ok){const j=await r.json();shas[k]=j.content.sha;save(SK,shas);return true}
   if(r.status===401){tok=null;try{localStorage.removeItem(TK)}catch(e){};throw new Error("401")}
   if(r.status!==409&&r.status!==422)throw new Error(""+r.status)}
  const g=await fetch(path,{headers:H(),cache:"no-store"});            // sha がずれた: 最新の sha を取って上書き
  if(g.ok)shas[k]=(await g.json()).sha;else if(g.status===404)delete shas[k];else throw new Error(""+g.status)}
 throw new Error("conflict")}
let flushing=null;
function flush(){if(!tok)return Promise.reject(new Error("no-token"));if(flushing)return flushing.then(()=>queue.length?flush():null);
 flushing=(async()=>{ui("busy","同期中…");try{while(queue.length){const k=queue[0];await pushOne(k);queue=queue.filter(x=>x!==k);save(QK,queue)}}
  finally{flushing=null;status()}})();
 flushing.catch(e=>{ui(tok?"err":"none",tok?"同期エラー(タップで再設定)":"記録の同期: 未設定(タップ)")});return flushing}
async function pull(){if(!tok)return;try{
 const r=await fetch(API+"/git/trees/HEAD?recursive=1",{headers:H(),cache:"no-store"});if(!r.ok)return;const j=await r.json();
 const changed=new Set();
 await Promise.all(j.tree.filter(f=>f.type==="blob"&&/^[\w-]+\/[^/]+\.json$/.test(f.path)).map(async f=>{
  const c=f.path.split("/")[0],id=decodeURIComponent(f.path.slice(c.length+1,-5)),k=c+"/"+id;
  if(shas[k]===f.sha||queue.includes(k))return;
  const b=await fetch(API+"/git/blobs/"+f.sha,{headers:{...H(),Accept:"application/vnd.github.raw+json"},cache:"force-cache"});if(!b.ok)return;
  try{put(c,id,JSON.parse(await b.text()));shas[k]=f.sha;changed.add(c)}catch(e){}}));
 save(SK,shas);changed.forEach(emit)}catch(e){}}
function sync(){pull().then(()=>queue.length&&flush().catch(()=>{}))}

// ---- Firestore 風の口 ----
class Q{constructor(c,q){this.c=c;this.q=q||{w:[],o:null,l:0}}
 where(f,op,v){return new Q(this.c,{...this.q,w:[...this.q.w,[f,op,v]]})}
 orderBy(f,d){return new Q(this.c,{...this.q,o:[f,d||"asc"]})}
 limit(n){return new Q(this.c,{...this.q,l:n})}
 get(){return Promise.resolve(snap(this.c,this.q))}
 onSnapshot(cb){const l={c:this.c,q:this.q,cb};listeners.push(l);setTimeout(()=>cb(snap(this.c,this.q)));return()=>{const i=listeners.indexOf(l);if(i>=0)listeners.splice(i,1)}}
 doc(id){const c=this.c;id=id==null?Date.now().toString(36)+Math.random().toString(36).slice(2,6):String(id);
  const w=d=>{put(c,id,d);enqueue(c,id);emit(c);status();return flush()};
  return{id,get:()=>{const d=(store[c]||{})[id];return Promise.resolve({id,exists:d!==undefined,data:()=>clone(d)})},
   set:(o,opt)=>w(opt&&opt.merge?{...((store[c]||{})[id]||{}),...clone(o)}:clone(o)),
   update:o=>w({...((store[c]||{})[id]||{}),...clone(o)}),
   delete:()=>w(undefined)}}}
const db={collection:c=>new Q(c)};
window.claude=window.claude||{use:n=>Promise.resolve(n==="db"?db:null)};
window.__karadaSync={sync,flush,setup};
const go=()=>{status();sync()};
if(document.readyState==="loading")document.addEventListener("DOMContentLoaded",go);else go();
document.addEventListener("visibilitychange",()=>{if(document.visibilityState==="visible")sync()});
addEventListener("online",()=>queue.length&&flush().catch(()=>{}));
})();
