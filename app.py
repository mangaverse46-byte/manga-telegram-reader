from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import time
import sqlite3
import threading
from urllib.parse import parse_qsl
from aiohttp import web

BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
READER_API_KEY = os.environ.get("READER_API_KEY", "")
SESSION_TTL = max(60, int(os.environ.get("SESSION_TTL", "7200")))
DB_PATH = os.environ.get(
    "SESSION_DB_PATH",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "reader_sessions.sqlite3"),
)
DB_LOCK = threading.RLock()


def db_connect():
    directory = os.path.dirname(os.path.abspath(DB_PATH))
    os.makedirs(directory, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 30000")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def db_execute(callback):
    # sqlite's connection context manager commits but does not close the connection.
    # Always close explicitly so requests do not accumulate open handles.
    with DB_LOCK:
        conn = db_connect()
        try:
            result = callback(conn)
            conn.commit()
            return result
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


def init_db():
    def setup(conn):
        conn.execute("""
            CREATE TABLE IF NOT EXISTS reader_sessions (
                token TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                chapters_json TEXT NOT NULL,
                expires REAL NOT NULL,
                created REAL NOT NULL
            )
        """)
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(reader_sessions)").fetchall()}
        if "bot_username" not in columns:
            conn.execute("ALTER TABLE reader_sessions ADD COLUMN bot_username TEXT")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_reader_sessions_expires ON reader_sessions(expires)")
    db_execute(setup)


def clean_sessions():
    db_execute(lambda conn: conn.execute(
        "DELETE FROM reader_sessions WHERE expires <= ?", (time.time(),)
    ))


def get_session(token: str):
    # Do not run a global cleanup on every page/data request. Check this token only;
    # this avoids an unnecessary write transaction on every reader request.
    def query(conn):
        return conn.execute(
            "SELECT user_id, title, chapters_json, expires, bot_username FROM reader_sessions WHERE token = ? AND expires > ?",
            (token, time.time()),
        ).fetchone()
    row = db_execute(query)
    if row is None:
        return None
    try:
        chapters = json.loads(row["chapters_json"])
    except (TypeError, json.JSONDecodeError):
        return None
    return {
        "user_id": int(row["user_id"]),
        "title": row["title"],
        "bot_username": row["bot_username"] or "",
        "chapters": chapters,
        "expires": float(row["expires"]),
    }

HTML = r"""<!doctype html>
<html lang="ar" dir="rtl"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no">
<meta name="theme-color" content="#101114"><title>قارئ المانجا</title>
<style>
:root{color-scheme:dark;--bg:#090a0f;--panel:rgba(19,20,27,.92);--line:rgba(224,190,125,.16);--gold:#d8b779;--gold2:#f2dcae;--muted:#9293a0;--text:#f7f3ea}
*{box-sizing:border-box}
html{background:var(--bg);scroll-behavior:smooth;overscroll-behavior-y:contain;-webkit-overflow-scrolling:touch;overflow-anchor:none}
body{margin:0;touch-action:pan-y;overflow-anchor:none;background:radial-gradient(ellipse at 50% -18%,rgba(131,99,51,.19),transparent 54%),linear-gradient(180deg,#0b0c11,#08090d 42%);color:var(--text);font-family:system-ui,-apple-system,"Segoe UI",sans-serif;min-height:100vh}
header{position:fixed;top:0;left:0;right:0;z-index:30;min-height:66px;transition:transform .24s ease,opacity .24s ease;padding:11px 16px;display:flex;align-items:center;gap:12px;background:rgba(12,13,18,.86);backdrop-filter:blur(22px);-webkit-backdrop-filter:blur(22px);border-bottom:1px solid var(--line);box-shadow:0 10px 34px rgba(0,0,0,.24)}
header:before{content:"読";width:38px;height:38px;flex:0 0 38px;display:grid;place-items:center;border:1px solid rgba(224,190,125,.3);border-radius:13px;background:linear-gradient(145deg,rgba(224,190,125,.16),rgba(224,190,125,.035));color:var(--gold2);font-size:19px;font-weight:800;box-shadow:inset 0 1px rgba(255,255,255,.06),0 5px 18px #0004}
#title{font-size:14px;font-weight:800;letter-spacing:.1px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;flex:1;color:#fffaf0}
#counter{font-size:11px;color:var(--gold2);white-space:nowrap;padding:8px 11px;border:1px solid var(--line);border-radius:12px;background:linear-gradient(145deg,rgba(224,190,125,.11),rgba(224,190,125,.035));font-variant-numeric:tabular-nums;box-shadow:inset 0 1px rgba(255,255,255,.04)}
#chapters{position:fixed;top:66px;left:0;right:0;z-index:29;transition:transform .24s ease,opacity .24s ease;display:flex;gap:8px;overflow-x:auto;overscroll-behavior-x:contain;padding:11px 14px;background:rgba(13,14,19,.88);backdrop-filter:blur(20px);-webkit-backdrop-filter:blur(20px);border-bottom:1px solid rgba(255,255,255,.045);scrollbar-width:none}
#chapters::-webkit-scrollbar{display:none}
button{appearance:none;flex:0 0 auto;border:1px solid rgba(255,255,255,.085);border-radius:12px;padding:10px 15px;background:linear-gradient(180deg,rgba(39,40,49,.96),rgba(25,26,33,.96));color:#c9c9d0;font:650 12px system-ui;white-space:nowrap;transition:transform .18s ease,border-color .18s ease,background .18s ease,box-shadow .18s ease}
button:active{transform:scale(.97)}
button.active{color:#211a0e;background:linear-gradient(135deg,#f4dfb0,#c49a5a);border-color:#e8cb91;box-shadow:0 5px 18px rgba(190,145,71,.2),inset 0 1px rgba(255,255,255,.55)}
#reader-actions{position:fixed;top:119px;left:0;right:0;z-index:28;transition:transform .24s ease,opacity .24s ease;display:flex;justify-content:center;align-items:center;gap:8px;flex-wrap:wrap;padding:9px 12px;background:rgba(13,14,19,.82);backdrop-filter:blur(18px);-webkit-backdrop-filter:blur(18px);border-bottom:1px solid rgba(255,255,255,.045)}
#reader-actions button{padding:9px 13px;border-radius:11px}
#reader-actions button:first-child{border-color:rgba(224,190,125,.22);color:var(--gold2)}
#zoomIn{min-width:40px;font-size:17px;color:var(--gold2)}
body.toolbar-hidden header,body.toolbar-hidden #chapters,body.toolbar-hidden #reader-actions{transform:translateY(-120%);opacity:0;pointer-events:none}
main{max-width:900px;margin:0 auto;padding:174px 0 36px}
#pages{display:block;width:100%;overflow:visible;border-radius:0;touch-action:pan-y;isolation:isolate;overflow-anchor:none;background:#0c0d11}
.page-frame{position:relative;display:block;width:100%;margin:0;padding:0;overflow:hidden;touch-action:pan-y;contain:layout paint;overflow-anchor:none;background:transparent}
.page-frame img{display:block;width:100%;height:auto;border:0;margin:0;padding:0;transform-origin:0 0;-webkit-transform-origin:0 0;will-change:transform;overflow-anchor:none}
.page-frame.zoomed{touch-action:none}
img{display:block;width:100%;height:auto;min-height:100px;object-fit:contain;background:#0c0d11;border:0;margin:0;padding:0}
.status{text-align:center;color:#b5b3bd;padding:42px 22px;font-size:13px;line-height:1.9;background:linear-gradient(145deg,rgba(27,28,36,.92),rgba(16,17,23,.92));border:1px solid rgba(224,190,125,.12);border-radius:18px;margin:24px 14px;box-shadow:0 16px 42px #0003}
.error{color:#ffaaaa}
#chapterPicker{position:fixed;inset:0;z-index:60;display:flex;align-items:flex-end;justify-content:center;padding:16px;background:rgba(0,0,0,.62);backdrop-filter:blur(7px);-webkit-backdrop-filter:blur(7px);opacity:0;visibility:hidden;transition:opacity .2s,visibility .2s}
#chapterPicker.open{opacity:1;visibility:visible}
#chapterPanel{width:min(100%,560px);max-height:min(76vh,680px);display:flex;flex-direction:column;overflow:hidden;border:1px solid rgba(224,190,125,.2);border-radius:24px 24px 18px 18px;background:linear-gradient(160deg,#202129,#111218);box-shadow:0 24px 80px #000a;transform:translateY(18px);transition:transform .22s}
#chapterPicker.open #chapterPanel{transform:translateY(0)}
#chapterPanelHead{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:17px 18px;border-bottom:1px solid rgba(255,255,255,.07);color:#f5e6c6;font-size:15px;font-weight:800}
#chapterPanelHead:before{content:"";width:28px;height:3px;position:absolute;top:9px;left:calc(50% - 14px);border-radius:9px;background:rgba(255,255,255,.22)}
#chapterPanelHead button{padding:7px 12px;color:#d6c29d}
#chapterList{overflow:auto;overscroll-behavior:contain;display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:9px;padding:14px}
#chapterList button{width:100%;min-width:0;overflow:hidden;text-overflow:ellipsis;text-align:center;padding:12px 9px}
@media(min-width:700px){main{padding:0 18px 36px}#pages{border:1px solid rgba(255,255,255,.055);box-shadow:0 18px 55px rgba(0,0,0,.25)}#chapterPicker{align-items:center}#chapterPanel{border-radius:24px}}
@media(max-width:420px){header{padding-inline:12px}#title{font-size:13px}#counter{font-size:10px;padding:7px 8px}#reader-actions{gap:6px}#reader-actions button{font-size:11px;padding:9px 10px}main{padding-top:174px}}
@media(prefers-reduced-motion:reduce){html{scroll-behavior:auto}button,#chapterPanel,#chapterPicker{transition:none}}
</style></head><body>
<header><div id="title">قارئ المانجا</div><div id="counter"></div></header>
<nav id="chapters"></nav><div id="reader-actions"><button id="chapterPickerOpen" type="button">📚 الفصول</button><button id="zoomReset" type="button">إعادة ضبط الصورة</button><button id="zoomIn" type="button">＋</button></div><div id="chapterPicker" aria-hidden="true"><section id="chapterPanel"><div id="chapterPanelHead"><span>قائمة الفصول</span><button id="chapterClose" type="button">إغلاق</button></div><div id="chapterList"></div></section></div><main id="pages"><div class="status">جارٍ تجهيز الفصل...</div></main>
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<script>
(()=>{const tg=window.Telegram&&Telegram.WebApp;if(tg){tg.ready();tg.expand();if(tg.setHeaderColor)tg.setHeaderColor('#17181d');}
const token=location.pathname.split('/').filter(Boolean).pop(),initData=tg?tg.initData:'';
const headers={'X-Telegram-Init-Data':initData},title=document.getElementById('title'),nav=document.getElementById('chapters'),pages=document.getElementById('pages'),counter=document.getElementById('counter');let botUsername='';
const chapterPicker=document.getElementById('chapterPicker'),chapterList=document.getElementById('chapterList');
function closeChapterPicker(){chapterPicker.classList.remove('open');chapterPicker.setAttribute('aria-hidden','true');}
document.getElementById('chapterPickerOpen').onclick=()=>{chapterPicker.classList.add('open');chapterPicker.setAttribute('aria-hidden','false');};
document.getElementById('chapterClose').onclick=closeChapterPicker;
chapterPicker.addEventListener('click',e=>{if(e.target===chapterPicker)closeChapterPicker();});

let chapters=[],currentChapterIndex=0,lastZoomFrame=null;
let scrollTick=false;
window.addEventListener('scroll',()=>{
 if(scrollTick)return;scrollTick=true;
 requestAnimationFrame(()=>{
  document.body.classList.toggle('toolbar-hidden',window.scrollY>8);
  scrollTick=false;
 });
},{passive:true});
const clamp=(v,min,max)=>Math.max(min,Math.min(max,v));
function zoomOf(frame){return frame?Number(frame.dataset.zoom||1):1;}
function metrics(frame){
 const img=frame.querySelector('img'),width=frame.clientWidth;
 if(!img||!img.naturalWidth||!img.naturalHeight||!width)return {img,baseH:0,width};
 return {img,baseH:width*img.naturalHeight/img.naturalWidth,width};
}
function paintZoom(frame,anchorX=null,anchorY=null,nextZoom=null){
 if(!frame)return;
 const old=zoomOf(frame),z=clamp(nextZoom==null?old:nextZoom,1,4);
 const {img,baseH,width}=metrics(frame);if(!img||!baseH)return;
 let tx=Number(frame.dataset.tx||0),ty=Number(frame.dataset.ty||0);
 if(anchorX!==null&&anchorY!==null&&z!==old){
  const rect=frame.getBoundingClientRect(),px=anchorX-rect.left,py=anchorY-rect.top;
  tx=px-(px-tx)*(z/old);ty=py-(py-ty)*(z/old);
 }
 if(z<=1.001){resetFrame(frame);return;}
 const scaledW=width*z,scaledH=baseH*z;
 tx=clamp(tx,width-scaledW,0);ty=clamp(ty,baseH-scaledH,0);
 frame.dataset.zoom=String(z);frame.dataset.tx=String(tx);frame.dataset.ty=String(ty);
 frame.classList.add('zoomed');frame.style.height=baseH+'px';
 img.style.position='absolute';img.style.top='0';img.style.left='0';img.style.width='100%';
 img.style.transformOrigin='0 0';img.style.webkitTransformOrigin='0 0';
 img.style.transform='translate('+tx+'px,'+ty+'px) scale('+z+')';img.style.webkitTransform=img.style.transform;
}
function resetFrame(frame){
 if(!frame)return;frame.dataset.zoom='1';frame.dataset.tx='0';frame.dataset.ty='0';
 frame.classList.remove('zoomed');frame.style.height='auto';
 const img=frame.querySelector('img');if(img){img.style.position='relative';img.style.top='';img.style.left='';img.style.width='100%';img.style.transform='none';img.style.webkitTransform='none';}
}
function resetZoom(){pages.querySelectorAll('.page-frame').forEach(resetFrame);lastZoomFrame=null;}
function setZoom(frame,next){if(!frame)return;lastZoomFrame=frame;paintZoom(frame,null,null,next);}
function bindGestures(frame){
 let startDistance=0,startZoom=1,startX=0,startY=0,startTx=0,startTy=0,mode='';
 let anchorImageX=0,anchorImageY=0,startRectLeft=0,startRectTop=0,baseHeight=0;
 frame.addEventListener('touchstart',e=>{
  lastZoomFrame=frame;
  if(e.touches.length===2){
   const a=e.touches[0],b=e.touches[1],rect=frame.getBoundingClientRect();
   startDistance=Math.hypot(a.clientX-b.clientX,a.clientY-b.clientY);
   startZoom=zoomOf(frame);startX=(a.clientX+b.clientX)/2;startY=(a.clientY+b.clientY)/2;
   startTx=Number(frame.dataset.tx||0);startTy=Number(frame.dataset.ty||0);
   startRectLeft=rect.left;startRectTop=rect.top;
   const m=metrics(frame);baseHeight=m.baseH;
   anchorImageX=(startX-startRectLeft-startTx)/startZoom;
   anchorImageY=(startY-startRectTop-startTy)/startZoom;mode='pinch';
  }else if(e.touches.length===1&&zoomOf(frame)>1){
   startX=e.touches[0].clientX;startY=e.touches[0].clientY;
   startTx=Number(frame.dataset.tx||0);startTy=Number(frame.dataset.ty||0);mode='pan';
  }
 },{passive:true});
 frame.addEventListener('touchmove',e=>{
  if(e.touches.length===2&&mode==='pinch'&&startDistance>0){
   e.preventDefault();
   const a=e.touches[0],b=e.touches[1],midX=(a.clientX+b.clientX)/2,midY=(a.clientY+b.clientY)/2;
   const distance=Math.hypot(a.clientX-b.clientX,a.clientY-b.clientY),z=clamp(startZoom*(distance/startDistance),1,4);
   if(z<=1.001){resetFrame(frame);return;}
   const {img,width}=metrics(frame);if(!img||!baseHeight)return;
   const scaledW=width*z,scaledH=baseHeight*z;
   const tx=clamp(midX-startRectLeft-anchorImageX*z,width-scaledW,0);
   const ty=clamp(midY-startRectTop-anchorImageY*z,baseHeight-scaledH,0);
   frame.dataset.zoom=String(z);frame.dataset.tx=String(tx);frame.dataset.ty=String(ty);
   frame.classList.add('zoomed');frame.style.height=baseHeight+'px';
   img.style.position='absolute';img.style.top='0';img.style.left='0';img.style.width='100%';
   img.style.transformOrigin='0 0';img.style.webkitTransformOrigin='0 0';
   img.style.transform='translate('+tx+'px,'+ty+'px) scale('+z+')';img.style.webkitTransform=img.style.transform;
  }else if(e.touches.length===1&&mode==='pan'&&zoomOf(frame)>1){
   e.preventDefault();const t=e.touches[0],z=zoomOf(frame),{img,baseH,width}=metrics(frame);if(!img||!baseH)return;
   const tx=clamp(startTx+t.clientX-startX,width-width*z,0);
   const ty=clamp(startTy+t.clientY-startY,baseH-baseH*z,0);
   frame.dataset.tx=String(tx);frame.dataset.ty=String(ty);
   img.style.transform='translate('+tx+'px,'+ty+'px) scale('+z+')';img.style.webkitTransform=img.style.transform;
  }
 },{passive:false});
 frame.addEventListener('touchend',e=>{
  if(e.touches.length===0){mode='';startDistance=0;}
  else if(e.touches.length===1&&zoomOf(frame)>1){
   mode='pan';startX=e.touches[0].clientX;startY=e.touches[0].clientY;
   startTx=Number(frame.dataset.tx||0);startTy=Number(frame.dataset.ty||0);
  }
 },{passive:true});
 frame.addEventListener('dblclick',e=>{e.preventDefault();if(zoomOf(frame)>1){resetFrame(frame);lastZoomFrame=null;return;}lastZoomFrame=frame;paintZoom(frame,e.clientX,e.clientY,2);});
 frame.addEventListener('click',()=>{lastZoomFrame=frame;});
}
function status(t,e=false){pages.innerHTML='';const d=document.createElement('div');d.className='status'+(e?' error':'');d.textContent=t;pages.appendChild(d);}
async function openChapter(i){currentChapterIndex=i;resetZoom();nav.querySelectorAll('button').forEach((b,n)=>b.classList.toggle('active',n===i));chapterList.querySelectorAll('button').forEach((b,n)=>b.classList.toggle('active',n===i));pages.innerHTML='';counter.textContent='الفصل '+(i+1)+' / '+chapters.length;
const ch=chapters[i];if(!ch||!ch.images?.length){status('لا توجد صور لهذا الفصل',true);return;}
pages.innerHTML='';
ch.images.forEach((url,n)=>{const frame=document.createElement('div');frame.className='page-frame';frame.dataset.zoom='1';frame.dataset.tx='0';frame.dataset.ty='0';frame.style.width='100%';frame.style.position='relative';frame.style.overflow='hidden';frame.style.margin='0';frame.style.padding='0';frame.style.touchAction='pan-y';const im=document.createElement('img');im.loading=n<2?'eager':'lazy';im.decoding='async';im.alt='صفحة '+(n+1);im.src=url;im.draggable=false;im.style.display='block';im.style.width='100%';im.style.maxWidth='100%';im.style.height='auto';im.style.margin='0';im.style.padding='0';im.style.border='0';im.style.touchAction='pan-y';im.onerror=()=>{im.alt='تعذر تحميل الصفحة '+(n+1);};frame.appendChild(im);bindGestures(frame);pages.appendChild(frame);});
counter.textContent='الفصل '+(i+1)+' / '+chapters.length+' · '+ch.images.length+' صفحة';window.scrollTo(0,0);}
document.getElementById('zoomIn').onclick=()=>{const frame=lastZoomFrame||document.querySelector('#pages .page-frame');if(frame)setZoom(frame,zoomOf(frame)+.25);};document.getElementById('zoomReset').onclick=resetZoom;
async function init(){try{if(!initData)throw Error('افتح القارئ من داخل تيليجرام');
const r=await fetch('/api/reader/'+encodeURIComponent(token),{headers});const d=await r.json();if(!r.ok)throw Error(d.error||'جلسة القراءة غير صالحة');
title.textContent=d.title||'قارئ المانجا';botUsername=String(d.bot_username||'').replace(/^@/,'');chapters=d.chapters||[];nav.innerHTML='';
chapterList.innerHTML='';chapters.forEach((c,i)=>{const b=document.createElement('button');b.type='button';b.textContent=c.title||('فصل '+(i+1));b.onclick=()=>{closeChapterPicker();openChapter(i);};chapterList.appendChild(b);});
if(chapters.length)openChapter(0);else status('لا توجد فصول');}catch(e){status(e.message||'تعذر فتح القارئ',true);}}
init();})();
</script></body></html>"""

def telegram_user_id(init_data: str) -> int | None:
    if not BOT_TOKEN or not init_data or len(init_data) > 8192:
        return None
    try:
        values = dict(parse_qsl(init_data, keep_blank_values=True, strict_parsing=True))
        received = values.pop("hash", "")
        if not received:
            return None
        check = "\n".join(f"{k}={v}" for k, v in sorted(values.items()))
        secret = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
        expected = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, received):
            return None
        auth_date = int(values.get("auth_date", "0"))
        if auth_date <= 0 or abs(time.time() - auth_date) > 86400:
            return None
        user = json.loads(values.get("user", "{}"))
        return int(user["id"])
    except (ValueError, TypeError, KeyError, json.JSONDecodeError):
        return None

@web.middleware
async def security_headers(request, handler):
    response = await handler(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Cache-Control", "no-store")
    return response

async def homepage(_):
    return web.Response(
        text="""<!doctype html>
<html lang="ar" dir="rtl">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="theme-color" content="#101114"><title>Manga Virus | قارئ المانجا</title>
<style>
:root{color-scheme:dark;--gold:#d6b36b;--light:#f0d69b}
*{box-sizing:border-box}
body{margin:0;min-height:100vh;display:grid;place-items:center;padding:24px;background:radial-gradient(ellipse at 50% 0,rgba(145,105,45,.2),transparent 55%),#08090d;color:#f5f1e8;font-family:system-ui,-apple-system,"Segoe UI",sans-serif}
main{width:min(100%,520px);padding:38px 26px;text-align:center;border:1px solid rgba(214,179,105,.2);border-radius:22px;background:rgba(20,21,28,.88);box-shadow:0 24px 80px #0008}
.logo{width:62px;height:62px;margin:0 auto 20px;display:grid;place-items:center;border:1px solid rgba(214,179,105,.45);border-radius:19px;color:var(--light);font-size:27px;background:rgba(214,179,105,.08)}
h1{font-size:23px;margin:0 0 10px;color:var(--light)}
p{margin:0;color:#aaaab4;line-height:1.9;font-size:14px}
.status{display:inline-flex;align-items:center;gap:8px;margin-top:26px;padding:9px 14px;border:1px solid rgba(94,190,133,.22);border-radius:999px;background:rgba(94,190,133,.07);color:#a5e2bc;font-size:12px}
.dot{width:7px;height:7px;border-radius:50%;background:#66d391;box-shadow:0 0 12px #66d391}
small{display:block;margin-top:26px;color:#696b77;font-size:11px}
</style></head><body><main><div class="logo">読</div><h1>قارئ المانجا و المانهوا</h1><p>خدمة القراءة الخاصة ببوت Manga Virus.<br>افتح رابط الفصل من داخل تيليجرام لبدء القراءة.</p><div class="status"><span class="dot"></span> الخدمة متاحة</div><small>Manga Virus Reader Service</small></main></body></html>""",
        content_type="text/html",
    )


async def health(_):
    try:
        def check(conn):
            conn.execute("SELECT 1").fetchone()
            count = conn.execute("SELECT COUNT(*) FROM reader_sessions").fetchone()[0]
            return int(count)
        sessions = db_execute(check)
        return web.json_response({
            "ok": True,
            "service": "manga-telegram-reader",
            "database": "ok",
            "session_count": sessions,
            "session_ttl": SESSION_TTL,
            "database_file": os.path.basename(DB_PATH),
        })
    except Exception:
        return web.json_response({
            "ok": False,
            "service": "manga-telegram-reader",
            "database": "error",
        }, status=503)

async def create_session(request):
    if not READER_API_KEY or not hmac.compare_digest(request.headers.get("X-Reader-Key", ""), READER_API_KEY):
        return web.json_response({"error": "unauthorized"}, status=401)
    try:
        data = await request.json()
        uid = int(data["user_id"])
        # The reader no longer depends on the bot username or PDF deep-link flow.
        bot_username = ""
        chapters = data["chapters"]
        title = str(data.get("title") or "Manga")[:160]
        if not isinstance(chapters, list) or not 1 <= len(chapters) <= 100:
            raise ValueError("chapters must contain 1..100 entries")
        safe_chapters = []
        total_images = 0
        for chapter in chapters:
            if not isinstance(chapter, dict):
                raise ValueError("invalid chapter")
            images = chapter.get("images")
            if not isinstance(images, list) or not images or len(images) > 300:
                raise ValueError("each chapter must contain 1..300 image URLs")
            safe_images = []
            for url in images:
                if not isinstance(url, str) or not url.startswith("https://") or len(url) > 4096:
                    raise ValueError("only HTTPS image URLs are accepted")
                safe_images.append(url)
            total_images += len(safe_images)
            source_id = str(chapter.get("source_id") or "").strip()
            chapter_meta = chapter.get("chapter")
            if not source_id or len(source_id) > 100 or not isinstance(chapter_meta, dict):
                raise ValueError("chapter source metadata is required")
            try:
                encoded_meta = json.dumps(chapter_meta, ensure_ascii=False)
            except (TypeError, ValueError):
                raise ValueError("invalid chapter metadata")
            if len(encoded_meta) > 12000:
                raise ValueError("chapter metadata is too large")
            safe_chapters.append({
                "title": str(chapter.get("title") or "Chapter")[:80],
                "images": safe_images,
                "source_id": source_id,
                "chapter": chapter_meta,
            })
        if total_images > 3000:
            raise ValueError("too many images in one reading session")
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        return web.json_response({"error": str(exc)}, status=400)
    base = os.environ.get("PUBLIC_BASE_URL", "").rstrip("/")
    if not base.startswith("https://"):
        return web.json_response({"error": "PUBLIC_BASE_URL must be an HTTPS URL"}, status=503)
    clean_sessions()
    token = secrets.token_urlsafe(32)
    now = time.time()
    expires = now + SESSION_TTL
    try:
        def insert(conn):
            conn.execute(
                "INSERT INTO reader_sessions(token, user_id, title, chapters_json, expires, created, bot_username) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (token, uid, title, json.dumps(safe_chapters, ensure_ascii=False), expires, now, bot_username),
            )
            # Read-after-write verification: never hand the bot a URL for a session
            # that was not actually committed and can be read from this database.
            row = conn.execute(
                "SELECT token FROM reader_sessions WHERE token = ? AND expires > ?",
                (token, time.time()),
            ).fetchone()
            if row is None:
                raise sqlite3.IntegrityError("session write verification failed")
        db_execute(insert)
    except (sqlite3.Error, OSError) as exc:
        print(f"[reader] session_store_failed error={type(exc).__name__}: {exc}", flush=True)
        return web.json_response({"error": "session storage unavailable"}, status=503)
    print(f"[reader] session_created user_id={uid} expires_in={SESSION_TTL} db={os.path.basename(DB_PATH)}", flush=True)
    return web.json_response({"token": token, "url": f"{base}/reader/{token}", "expires_in": SESSION_TTL})

def authorized(request, token):
    session = get_session(token)
    if not session:
        return None
    uid = telegram_user_id(request.headers.get("X-Telegram-Init-Data", ""))
    if uid is None or uid != session["user_id"]:
        return None
    return session

SESSION_EXPIRED_HTML = r"""<!doctype html>
<html lang="ar" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="theme-color" content="#090a0e">
<title>انتهت جلسة القراءة | Manga Virus</title>
<style>
:root{color-scheme:dark;--gold:#d8b779;--gold2:#f4dfb0;--muted:#a4a5af}
*{box-sizing:border-box}
body{margin:0;min-height:100svh;display:grid;place-items:center;padding:24px 18px;background:radial-gradient(ellipse at 50% 10%,rgba(176,135,67,.17),transparent 48%),radial-gradient(ellipse at 50% 100%,rgba(88,64,35,.12),transparent 42%),#090a0e;color:#f5f1e8;font-family:system-ui,-apple-system,"Segoe UI",sans-serif}
main{width:min(100%,470px);text-align:center;position:relative;padding:34px 25px 28px;border:1px solid rgba(216,183,121,.2);border-radius:26px;background:linear-gradient(155deg,rgba(29,29,35,.96),rgba(15,16,21,.97));box-shadow:0 28px 90px #0009, inset 0 1px rgba(255,255,255,.045);overflow:hidden}
main:before{content:"";position:absolute;inset:0 18% auto;height:1px;background:linear-gradient(90deg,transparent,var(--gold),transparent);opacity:.7}
.art{width:174px;height:150px;margin:0 auto 18px;position:relative;display:grid;place-items:center}
.orbit{position:absolute;width:136px;height:136px;border:1px solid rgba(216,183,121,.22);border-radius:50%;box-shadow:0 0 42px rgba(216,183,121,.08),inset 0 0 32px rgba(216,183,121,.05)}
.hourglass{width:82px;height:106px;filter:drop-shadow(0 0 18px rgba(216,183,121,.25))}
.spark{position:absolute;color:var(--gold2);font-size:18px;opacity:.8}
.s1{top:12px;right:27px}.s2{bottom:13px;left:22px;font-size:13px}
.tag{display:inline-flex;align-items:center;gap:7px;padding:7px 12px;border:1px solid rgba(216,183,121,.2);border-radius:999px;background:rgba(216,183,121,.07);color:var(--gold2);font-size:11px;font-weight:700;letter-spacing:.2px}
.tag i{width:6px;height:6px;border-radius:50%;background:#d8b779;box-shadow:0 0 10px #d8b779}
h1{font-size:23px;line-height:1.55;margin:17px 0 9px;font-weight:800;color:#fffaf0}
h1 span{color:var(--gold2)}
p{margin:0 auto;color:var(--muted);font-size:14px;line-height:2;max-width:330px}
.action{display:flex;align-items:center;justify-content:center;gap:10px;margin:25px auto 0;min-height:49px;padding:0 20px;border:1px solid rgba(244,223,176,.55);border-radius:14px;background:linear-gradient(135deg,#ead5a6,#bd9659);color:#211b10;text-decoration:none;font-size:14px;font-weight:800;box-shadow:0 9px 28px rgba(189,150,89,.16);transition:transform .2s,filter .2s}
.action:active{transform:scale(.98);filter:brightness(.95)}
.action svg{width:18px;height:18px}
.hint{margin-top:17px!important;font-size:11px!important;color:#777985!important}
.brand{margin-top:27px;padding-top:17px;border-top:1px solid rgba(255,255,255,.055);color:#777985;font-size:10px;letter-spacing:2px}
@media(max-width:380px){main{padding:27px 18px 23px}h1{font-size:21px}.art{height:135px}}
</style>
</head>
<body>
<main>
 <div class="art" aria-hidden="true">
  <div class="orbit"></div><span class="spark s1">✦</span><span class="spark s2">✧</span>
  <svg class="hourglass" viewBox="0 0 100 130" fill="none" xmlns="http://www.w3.org/2000/svg">
   <path d="M25 8H75M25 122H75M29 10C29 35 39 43 50 57C61 43 71 35 71 10M29 120C29 95 39 87 50 73C61 87 71 95 71 120" stroke="#E8D2A2" stroke-width="5" stroke-linecap="round"/>
   <path d="M34 18C35 37 43 43 50 52C57 43 65 37 66 18H34Z" fill="#D8B779" fill-opacity=".18"/>
   <path d="M34 112C35 93 43 87 50 78C57 87 65 93 66 112H34Z" fill="#D8B779" fill-opacity=".22"/>
   <path d="M43 103L50 91L57 103H43Z" fill="#E8D2A2"/>
   <path d="M50 58V76" stroke="#E8D2A2" stroke-width="2.5" stroke-linecap="round" stroke-dasharray="3 5"/>
   <path d="M25 8H75M25 122H75" stroke="#F4DFB0" stroke-width="7" stroke-linecap="round"/>
  </svg>
 </div>
 <div class="tag"><i></i> انتهت صلاحية الجلسة</div>
 <h1>جلسة القراءة <span>غير متاحة</span></h1>
 <p>انتهت صلاحية رابط القراءة أو لم تعد الجلسة موجودة. ارجع إلى البوت وافتح القارئ من جديد لمتابعة فصولك.</p>
 <a class="action" href="https://t.me/" rel="noopener">
  <svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M21 4L3.8 10.7c-1.2.5-1.2 1.2-.2 1.5l4.4 1.4 1.7 5.2c.2.6.1.8.7.8.5 0 .8-.2 1.1-.5l2.5-2.4 5.2 3.8c1 .5 1.7.2 1.9-.9L24 5.5C24.3 4.1 23.5 3.5 21 4Z" fill="currentColor"/><path d="M8 13.4L19.2 6.3" stroke="#fff4d8" stroke-width="1.2" stroke-linecap="round"/></svg>
  العودة إلى تيليجرام
 </a>
 <p class="hint">افتح محادثة البوت ثم اضغط على زر القراءة مجدداً.</p>
 <div class="brand">MANGA VIRUS · READER</div>
</main>
</body>
</html>"""

async def reader_page(request):
    token = request.match_info["token"]
    session = get_session(token)
    if session is None:
        print(f"[reader] session_not_found route=reader db={os.path.basename(DB_PATH)}", flush=True)
        return web.Response(
            text=SESSION_EXPIRED_HTML,
            status=404,
            content_type="text/html",
        )
    return web.Response(text=HTML, content_type="text/html")

async def reader_data(request):
    token = request.match_info["token"]
    session = authorized(request, token)
    if not session:
        return web.json_response({"error": "جلسة القراءة غير صالحة أو انتهت."}, status=403)
    return web.json_response({"title": session["title"], "bot_username": session["bot_username"], "chapters": [{"title": c["title"], "images": c["images"]} for c in session["chapters"]]})

async def internal_pdf_chapter(request):
    if not READER_API_KEY or not hmac.compare_digest(request.headers.get("X-Reader-Key", ""), READER_API_KEY):
        return web.json_response({"error": "unauthorized"}, status=401)
    try:
        data = await request.json()
        token = str(data.get("token") or "")
        uid = int(data["user_id"])
        index = int(data["index"])
        if not token or len(token) > 128 or index < 0:
            raise ValueError("invalid token or chapter index")
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        return web.json_response({"error": "invalid request"}, status=400)
    session = get_session(token)
    if not session or session["user_id"] != uid:
        return web.json_response({"error": "session unavailable"}, status=404)
    if index >= len(session["chapters"]):
        return web.json_response({"error": "chapter index out of range"}, status=404)
    chapter = session["chapters"][index]
    if not chapter.get("source_id") or not isinstance(chapter.get("chapter"), dict):
        return web.json_response({"error": "chapter PDF metadata unavailable"}, status=409)
    return web.json_response({
        "source_id": chapter["source_id"],
        "chapter": chapter["chapter"],
        "title": chapter["title"],
        "manga_title": session["title"],
        "index": index,
    })

def create_app():
    init_db()
    app = web.Application(client_max_size=8 * 1024 * 1024, middlewares=[security_headers])
    app.router.add_get("/", homepage)
    app.router.add_get("/health", health)
    app.router.add_post("/api/internal/sessions", create_session)
    app.router.add_post("/api/internal/pdf-chapter", internal_pdf_chapter)
    app.router.add_get("/reader/{token}", reader_page)
    app.router.add_get("/api/reader/{token}", reader_data)
    return app

if __name__ == "__main__":
    web.run_app(create_app(), host="0.0.0.0", port=int(os.environ.get("PORT", "8080")))
