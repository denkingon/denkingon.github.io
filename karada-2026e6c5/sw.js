const C="karada-f790fc30d6";
self.addEventListener("install",e=>{e.waitUntil(caches.open(C).then(c=>c.addAll(["./","sync.js","manifest.webmanifest","apple-touch-icon.png","icon-192.png"]).catch(()=>{})));self.skipWaiting()});
self.addEventListener("activate",e=>{e.waitUntil(caches.keys().then(ks=>Promise.all(ks.filter(k=>k!==C).map(k=>caches.delete(k)))).then(()=>self.clients.claim()))});
self.addEventListener("fetch",e=>{const r=e.request;if(r.method!=="GET")return;const u=new URL(r.url);const same=u.origin===location.origin;
 if(!same&&!/cdnjs\.cloudflare\.com|cdn\.jsdelivr\.net|fonts\.(googleapis|gstatic)\.com/.test(u.host))return;
 // 画面(index.html)と sw.js は新しい版を優先、圏外ならキャッシュ。他はキャッシュ優先
 if(same&&(r.mode==="navigate"||u.pathname.endsWith("/")||/index\.html$|sw\.js$|sync\.js$/.test(u.pathname))){
  e.respondWith(fetch(u.href,{cache:"no-store",credentials:"same-origin"}).then(res=>{const cp=res.clone();caches.open(C).then(c=>c.put(r,cp));return res}).catch(()=>caches.match(r).then(x=>x||caches.match("./"))));return}
 e.respondWith(caches.match(r).then(hit=>hit||fetch(r).then(res=>{if(res.ok||res.type==="opaque"){const cp=res.clone();caches.open(C).then(c=>c.put(r,cp))}return res})))});
