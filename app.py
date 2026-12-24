from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import time
from urllib.parse import parse_qsl
from aiohttp import web

BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
READER_API_KEY = os.environ.get("READER_API_KEY", "")
SESSION_TTL = int(os.environ.get("SESSION_TTL", "7200"))
SESSIONS: dict[str, dict] = {}

HTML = r"""<!doctype html>
<html lang="ar" dir="rtl"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no">
<meta name="theme-color" content="#101114"><title>قارئ المانجا</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#101114;color:#f4f4f5;font-family:system-ui,-apple-system,sans-serif}
header{position:sticky;top:0;z-index:5;background:#17181d;padding:10px 14px;display:flex;align-items:center;gap:10px;border-bottom:1px solid #292a30}
#title{font-size:14px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;flex:1}#counter{font-size:12px;color:#aaa}
#chapters{display:flex;gap:6px;overflow:auto;padding:8px;background:#17181d}
button{border:0;border-radius:9px;padding:8px 12px;background:#30323a;color:white;white-space:nowrap}
button.active{background:#6753d8}main{max-width:900px;margin:auto}
img{display:block;width:100%;height:auto;min-height:100px;object-fit:contain;background:#191a1f}
.status{text-align:center;color:#aaa;padding:24px;font-size:14px}.error{color:#ff8585}
</style></head><body>
<header><div id="title">قارئ المانجا</div><div id="counter"></div></header>
<nav id="chapters"></nav><main id="pages"><div class="status">جارٍ تجهيز الفصل...</div></main>
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<script>
(()=>{const tg=window.Telegram&&Telegram.WebApp;if(tg){tg.ready();tg.expand();if(tg.setHeaderColor)tg.setHeaderColor('#17181d');}
const token=location.pathname.split('/').filter(Boolean).pop(),initData=tg?tg.initData:'';
const headers={'X-Telegram-Init-Data':initData},title=document.getElementById('title'),nav=document.getElementById('chapters'),pages=document.getElementById('pages'),counter=document.getElementById('counter');
let chapters=[];
function status(t,e=false){pages.innerHTML='';const d=document.createElement('div');d.className='status'+(e?' error':'');d.textContent=t;pages.appendChild(d);}
async function openChapter(i){nav.querySelectorAll('button').forEach((b,n)=>b.classList.toggle('active',n===i));pages.innerHTML='';counter.textContent='الفصل '+(i+1)+' / '+chapters.length;
const ch=chapters[i];if(!ch||!ch.images?.length){status('لا توجد صور لهذا الفصل',true);return;}
ch.images.forEach((url,n)=>{const im=document.createElement('img');im.loading=n<2?'eager':'lazy';im.alt='صفحة '+(n+1);im.src=url;im.onerror=()=>{im.alt='تعذر تحميل الصفحة '+(n+1);};pages.appendChild(im);});
counter.textContent='الفصل '+(i+1)+' / '+chapters.length+' · '+ch.images.length+' صفحة';window.scrollTo(0,0);}
async function init(){try{if(!initData)throw Error('افتح القارئ من داخل تيليجرام');
const r=await fetch('/api/reader/'+encodeURIComponent(token),{headers});const d=await r.json();if(!r.ok)throw Error(d.error||'جلسة القراءة غير صالحة');
title.textContent=d.title||'قارئ المانجا';chapters=d.chapters||[];nav.innerHTML='';
chapters.forEach((c,i)=>{const b=document.createElement('button');b.textContent=c.title||('فصل '+(i+1));b.onclick=()=>openChapter(i);nav.appendChild(b);});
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

def clean_sessions():
    now = time.time()
    for key in list(SESSIONS):
        if SESSIONS[key]["expires"] <= now:
            SESSIONS.pop(key, None)

@web.middleware
async def security_headers(request, handler):
    response = await handler(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Cache-Control", "no-store")
    return response

async def health(_):
    return web.json_response({"ok": True, "service": "manga-telegram-reader"})

async def create_session(request):
    if not READER_API_KEY or not hmac.compare_digest(request.headers.get("X-Reader-Key", ""), READER_API_KEY):
        return web.json_response({"error": "unauthorized"}, status=401)
    try:
        data = await request.json()
        uid = int(data["user_id"])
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
            safe_chapters.append({"title": str(chapter.get("title") or "Chapter")[:80], "images": safe_images})
        if total_images > 3000:
            raise ValueError("too many images in one reading session")
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        return web.json_response({"error": str(exc)}, status=400)
    base = os.environ.get("PUBLIC_BASE_URL", "").rstrip("/")
    if not base.startswith("https://"):
        return web.json_response({"error": "PUBLIC_BASE_URL must be an HTTPS URL"}, status=503)
    clean_sessions()
    token = secrets.token_urlsafe(32)
    SESSIONS[token] = {"user_id": uid, "title": title, "chapters": safe_chapters, "expires": time.time() + SESSION_TTL}
    return web.json_response({"token": token, "url": f"{base}/reader/{token}", "expires_in": SESSION_TTL})

def authorized(request, token):
    clean_sessions()
    session = SESSIONS.get(token)
    if not session:
        return None
    uid = telegram_user_id(request.headers.get("X-Telegram-Init-Data", ""))
    if uid is None or uid != session["user_id"]:
        return None
    return session

async def reader_page(request):
    token = request.match_info["token"]
    clean_sessions()
    if token not in SESSIONS:
        return web.Response(text="انتهت صلاحية جلسة القراءة.", status=404, content_type="text/plain")
    return web.Response(text=HTML, content_type="text/html")

async def reader_data(request):
    token = request.match_info["token"]
    session = authorized(request, token)
    if not session:
        return web.json_response({"error": "جلسة القراءة غير صالحة أو انتهت."}, status=403)
    return web.json_response({"title": session["title"], "chapters": [{"title": c["title"], "images": c["images"]} for c in session["chapters"]]})

def create_app():
    app = web.Application(client_max_size=8 * 1024 * 1024, middlewares=[security_headers])
    app.router.add_get("/health", health)
    app.router.add_post("/api/internal/sessions", create_session)
    app.router.add_get("/reader/{token}", reader_page)
    app.router.add_get("/api/reader/{token}", reader_data)
    return app

if __name__ == "__main__":
    web.run_app(create_app(), host="0.0.0.0", port=int(os.environ.get("PORT", "8080")))
