import streamlit as st
import streamlit.components.v1 as components
import sqlite3
import random
import time
import io
import html
import socket
import ipaddress
from urllib.parse import urlparse
import qrcode
import zipfile

# ==========================================
# Page Configuration & Metadata
# ==========================================
st.set_page_config(
    page_title="Jet Send Star | 초고속 무로그인 우주 파일 전송",
    page_icon="✦",
    layout="centered",
    initial_sidebar_state="collapsed",
)

DB_PATH = "jetsend.db"

# ==========================================
# Database Operations (SQLite3)
# ==========================================
def init_db():
    conn = sqlite3.connect(DB_PATH, timeout=10.0)
    cursor = conn.cursor()
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS files (
            code TEXT PRIMARY KEY,
            filename TEXT NOT NULL,
            filesize INTEGER NOT NULL,
            filetype TEXT NOT NULL,
            data BLOB NOT NULL,
            created_at REAL NOT NULL,
            expires_at REAL NOT NULL,
            burn_after_download INTEGER DEFAULT 0,
            downloads_count INTEGER DEFAULT 0
        )
    """)
    conn.commit()
    conn.close()

def cleanup_expired():
    try:
        now = time.time()
        conn = sqlite3.connect(DB_PATH, timeout=10.0)
        cursor = conn.cursor()
        cursor.execute("DELETE FROM files WHERE expires_at < ?", (now,))
        conn.commit()
        conn.close()
    except Exception:
        pass

def generate_unique_code():
    cleanup_expired()
    conn = sqlite3.connect(DB_PATH, timeout=10.0)
    cursor = conn.cursor()
    while True:
        code = f"{random.randint(1000, 9999)}"
        cursor.execute("SELECT 1 FROM files WHERE code = ?", (code,))
        if not cursor.fetchone():
            conn.close()
            return code

def save_file_to_db(code, filename, filesize, filetype, data_bytes, duration_minutes, burn=False):
    cleanup_expired()
    now = time.time()
    expires_at = now + (duration_minutes * 60)
    conn = sqlite3.connect(DB_PATH, timeout=10.0)
    cursor = conn.cursor()
    cursor.execute("""
        INSERT INTO files (code, filename, filesize, filetype, data, created_at, expires_at, burn_after_download, downloads_count)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)
    """, (code, filename, filesize, filetype, data_bytes, now, expires_at, 1 if burn else 0))
    conn.commit()
    conn.close()
    return expires_at

def delete_file_from_db(code):
    try:
        conn = sqlite3.connect(DB_PATH, timeout=10.0)
        cursor = conn.cursor()
        cursor.execute("DELETE FROM files WHERE code = ?", (code,))
        conn.commit()
        conn.close()
    except Exception:
        pass

def get_file_from_db(code):
    cleanup_expired()
    now = time.time()
    conn = sqlite3.connect(DB_PATH, timeout=10.0)
    cursor = conn.cursor()
    cursor.execute("""
        SELECT code, filename, filesize, filetype, data, created_at, expires_at, burn_after_download, downloads_count
        FROM files
        WHERE code = ?
    """, (code,))
    row = cursor.fetchone()
    conn.close()
    if row:
        if row[6] < now:
            delete_file_from_db(code)
            return None
        return {
            "code": row[0],
            "filename": row[1],
            "filesize": row[2],
            "filetype": row[3],
            "data": row[4],
            "created_at": row[5],
            "expires_at": row[6],
            "burn_after_download": bool(row[7]),
            "downloads_count": row[8],
        }
    return None

def record_download_in_db(code):
    try:
        conn = sqlite3.connect(DB_PATH, timeout=10.0)
        cursor = conn.cursor()
        cursor.execute("SELECT burn_after_download FROM files WHERE code = ?", (code,))
        row = cursor.fetchone()
        if row:
            burn = bool(row[0])
            if burn:
                cursor.execute("DELETE FROM files WHERE code = ?", (code,))
            else:
                cursor.execute("UPDATE files SET downloads_count = downloads_count + 1 WHERE code = ?", (code,))
            conn.commit()
        conn.close()
    except Exception:
        pass

init_db()

# ==========================================
# Utility Helpers
# ==========================================
def get_local_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "localhost"

def is_local_or_private_host(host):
    if not host:
        return True
    lowered = host.lower()
    if lowered in ("localhost", "127.0.0.1", "::1", "0.0.0.0"):
        return True
    try:
        ip_obj = ipaddress.ip_address(host)
        return ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local
    except ValueError:
        return False

def get_app_base_url():
    try:
        ctx_url = getattr(st.context, "url", None)
        if ctx_url:
            parsed = urlparse(ctx_url)
            host = parsed.hostname or ""
            base = f"{parsed.scheme}://{parsed.netloc}{parsed.path}".rstrip("/")
            if not is_local_or_private_host(host):
                return base, True
            if host in ("localhost", "127.0.0.1", "::1"):
                local_ip = get_local_ip()
                if local_ip != "localhost":
                    port = parsed.port or 8501
                    return f"{parsed.scheme}://{local_ip}:{port}", False
            return base, False
    except Exception:
        pass

    try:
        headers = getattr(st.context, "headers", {}) or {}
        host_header = headers.get("X-Forwarded-Host") or headers.get("Host") or ""
        if host_header:
            host_only = host_header.split(",")[0].strip()
            hostname = host_only.split(":")[0]
            proto = headers.get("X-Forwarded-Proto") or (
                "http" if is_local_or_private_host(hostname) else "https"
            )
            proto = proto.split(",")[0].strip()
            if not is_local_or_private_host(hostname):
                return f"{proto}://{host_only}".rstrip("/"), True
            if hostname in ("localhost", "127.0.0.1"):
                port = host_only.split(":")[1] if ":" in host_only else "8501"
                local_ip = get_local_ip()
                if local_ip != "localhost":
                    return f"{proto}://{local_ip}:{port}", False
            return f"{proto}://{host_only}".rstrip("/"), False
    except Exception:
        pass

    local_ip = get_local_ip()
    return f"http://{local_ip}:8501", False

def format_size(bytes_size):
    if bytes_size is None or bytes_size < 0:
        return "0 B"
    for unit in ["B", "KB", "MB", "GB"]:
        if bytes_size < 1024.0:
            return f"{bytes_size:.1f} {unit}"
        bytes_size /= 1024.0
    return f"{bytes_size:.1f} TB"

def get_file_meta_info(filename):
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext in ["ppt", "pptx", "key"]:
        return "📊", "프레젠테이션 슬라이드", "#f97316"
    elif ext in ["pdf"]:
        return "📕", "PDF 문서", "#ef4444"
    elif ext in ["doc", "docx", "hwp", "txt"]:
        return "📝", "텍스트 / 워드 문서", "#3b82f6"
    elif ext in ["zip", "rar", "7z", "tar", "gz"]:
        return "📦", "압축 파일", "#a855f7"
    elif ext in ["png", "jpg", "jpeg", "gif", "webp", "svg"]:
        return "🖼️", "이미지 파일", "#10b981"
    elif ext in ["mp4", "mov", "avi", "mkv"]:
        return "🎬", "동영상 미디어", "#ec4899"
    elif ext in ["mp3", "wav", "m4a", "flac"]:
        return "🎵", "오디오 파일", "#06b6d4"
    else:
        return "📁", "일반 파일", "#64748b"

def show_destruction_burst():
    """Cinematic cosmic collision: impact flash, debris and expanding shockwaves."""
    components.html("""
    <script>(function(){
      const d=window.parent.document;
      const old=d.querySelector('.jet-cosmic-impact'); if(old) old.remove();
      const x=d.createElement('div'); x.className='jet-cosmic-impact';
      x.innerHTML='<div class="impact-core"></div><div class="impact-ring ring-a"></div><div class="impact-ring ring-b"></div><div class="impact-ring ring-c"></div><div class="impact-debris"></div><div class="impact-streaks"></div>';
      d.body.appendChild(x);
      setTimeout(()=>x.remove(),1900);
    })();</script>
    <style>
      .jet-cosmic-impact{position:fixed;inset:0;z-index:1000000;pointer-events:none;overflow:hidden;}
      .impact-core{position:absolute;left:50%;top:48%;width:3vmin;height:3vmin;border-radius:50%;transform:translate(-50%,-50%);background:#fff;box-shadow:0 0 5vmin 3vmin #fff,0 0 18vmin 9vmin #60a5fa,0 0 35vmin 18vmin #8b5cf6;animation:impactFlash .7s ease-out forwards;}
      .impact-ring{position:absolute;left:50%;top:48%;width:4vmin;height:4vmin;border:2px solid rgba(220,240,255,.95);border-radius:50%;transform:translate(-50%,-50%);box-shadow:0 0 35px rgba(96,165,250,.9),inset 0 0 25px rgba(255,255,255,.4);}
      .ring-a{animation:impactWave 1.25s cubic-bezier(.08,.55,.2,1) forwards}.ring-b{animation:impactWave 1.45s .12s cubic-bezier(.08,.55,.2,1) forwards;border-color:rgba(196,181,253,.8)}.ring-c{animation:impactWave 1.65s .24s cubic-bezier(.08,.55,.2,1) forwards;border-color:rgba(255,255,255,.55)}
      .impact-debris,.impact-streaks{position:absolute;inset:0;background:repeating-conic-gradient(from 0deg at 50% 48%,transparent 0deg 5deg,rgba(186,230,253,.85) 5.15deg 5.35deg,transparent 5.6deg 13deg);mask-image:radial-gradient(circle at 50% 48%,transparent 0 4%,#000 10%,transparent 58%);animation:debrisBlast 1.35s cubic-bezier(.1,.7,.2,1) forwards;}
      .impact-streaks{filter:blur(5px);opacity:.8;animation-duration:1.6s;transform:rotate(9deg) scale(1.2)}
      @keyframes impactFlash{0%{opacity:0;transform:translate(-50%,-50%) scale(.1)}12%{opacity:1;transform:translate(-50%,-50%) scale(1.8)}100%{opacity:0;transform:translate(-50%,-50%) scale(0)}}
      @keyframes impactWave{0%{width:2vmin;height:2vmin;opacity:1;border-width:5px}75%{opacity:.65}100%{width:180vmax;height:180vmax;opacity:0;border-width:1px}}
      @keyframes debrisBlast{0%{opacity:0;transform:scale(.05) rotate(0)}15%{opacity:1}100%{opacity:0;transform:scale(2.8) rotate(32deg)}}
    </style>
    """, height=0)

def generate_qr_image(url_string):
    qr = qrcode.QRCode(
        version=1,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=10,
        border=2,
    )
    qr.add_data(url_string)
    qr.make(fit=True)
    img = qr.make_image(fill_color="#0b0f19", back_color="#ffffff")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return buf.getvalue()

# ==========================================
# Apple-Grade Cosmic Glassmorphism CSS
# ==========================================
COSMIC_CSS = """<style>
@import url('https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@300;400;500;600;700;800&family=JetBrains+Mono:wght@500;700;800&display=swap');

html, body, [class*="css"] {
    font-family: -apple-system, BlinkMacSystemFont, "SF Pro Display", "Plus Jakarta Sans", Roboto, Helvetica, Arial, sans-serif;
    color: #f8fafc;
}

.stApp {
    background: radial-gradient(ellipse at 50% 100%, #0d1224 0%, #060813 50%, #020308 100%) !important;
    background-attachment: fixed !important;
    min-height: 100vh;
}

header[data-testid="stHeader"] {
    background: transparent !important;
}

.cosmic-nebula {
    position: fixed;
    top: 0;
    left: 0;
    width: 100vw;
    height: 100vh;
    pointer-events: none;
    z-index: 0;
    overflow: hidden;
}

.nebula-glow-1 {
    position: absolute;
    width: 650px;
    height: 650px;
    top: -120px;
    left: -120px;
    background: radial-gradient(circle, rgba(99, 102, 241, 0.20) 0%, rgba(99, 102, 241, 0) 70%);
    border-radius: 50%;
    filter: blur(60px);
    animation: driftSlow 18s ease-in-out infinite alternate;
}

.nebula-glow-2 {
    position: absolute;
    width: 750px;
    height: 750px;
    bottom: -160px;
    right: -120px;
    background: radial-gradient(circle, rgba(168, 85, 247, 0.18) 0%, rgba(168, 85, 247, 0) 70%);
    border-radius: 50%;
    filter: blur(70px);
    animation: driftSlow 22s ease-in-out infinite alternate-reverse;
}

.nebula-glow-3 {
    position: absolute;
    width: 550px;
    height: 550px;
    top: 40%;
    left: 50%;
    transform: translate(-50%, -50%);
    background: radial-gradient(circle, rgba(56, 189, 248, 0.12) 0%, rgba(56, 189, 248, 0) 70%);
    border-radius: 50%;
    filter: blur(80px);
}

@keyframes driftSlow {
    0% { transform: translate(0px, 0px) scale(1); }
    50% { transform: translate(40px, 30px) scale(1.1); }
    100% { transform: translate(-20px, 50px) scale(0.95); }
}

.shooting-star-1, .shooting-star-2, .shooting-star-3 {
    position: fixed;
    height: 2px;
    background: linear-gradient(90deg, #ffffff, rgba(255, 255, 255, 0.8), transparent);
    border-radius: 999px;
    filter: drop-shadow(0 0 8px rgba(186, 230, 253, 1));
    pointer-events: none;
    z-index: 0;
    opacity: 0;
}

.shooting-star-1 {
    top: 15%;
    left: 70%;
    width: 140px;
    transform: rotate(-35deg);
    animation: shoot1 8s linear infinite;
}

.shooting-star-2 {
    top: 45%;
    left: 85%;
    width: 110px;
    transform: rotate(-38deg);
    animation: shoot2 12s linear infinite 4s;
}

.shooting-star-3 {
    top: 8%;
    left: 30%;
    width: 160px;
    transform: rotate(-32deg);
    animation: shoot3 15s linear infinite 7s;
}

@keyframes shoot1 {
    0% { transform: translate(0, 0) rotate(-35deg); opacity: 0; }
    2% { opacity: 1; }
    8% { transform: translate(-300px, 210px) rotate(-35deg); opacity: 0; }
    100% { transform: translate(-300px, 210px) rotate(-35deg); opacity: 0; }
}

@keyframes shoot2 {
    0% { transform: translate(0, 0) rotate(-38deg); opacity: 0; }
    2% { opacity: 1; }
    7% { transform: translate(-250px, 195px) rotate(-38deg); opacity: 0; }
    100% { transform: translate(-250px, 195px) rotate(-38deg); opacity: 0; }
}

@keyframes shoot3 {
    0% { transform: translate(0, 0) rotate(-32deg); opacity: 0; }
    2% { opacity: 1; }
    6% { transform: translate(-350px, 218px) rotate(-32deg); opacity: 0; }
    100% { transform: translate(-350px, 218px) rotate(-32deg); opacity: 0; }
}

.stars-overlay {
    position: fixed;
    top: 0;
    left: 0;
    width: 100%;
    height: 100%;
    pointer-events: none;
    z-index: 0;
    background-image:
        radial-gradient(1.5px 1.5px at 20px 30px, #ffffff, rgba(0,0,0,0)),
        radial-gradient(1.2px 1.2px at 90px 140px, #e2e8f0, rgba(0,0,0,0)),
        radial-gradient(2px 2px at 150px 70px, #ffffff, rgba(0,0,0,0)),
        radial-gradient(1px 1px at 230px 210px, #cbd5e1, rgba(0,0,0,0)),
        radial-gradient(1.8px 1.8px at 310px 110px, #ffffff, rgba(0,0,0,0)),
        radial-gradient(1.2px 1.2px at 420px 260px, #93c5fd, rgba(0,0,0,0)),
        radial-gradient(2px 2px at 530px 90px, #ffffff, rgba(0,0,0,0)),
        radial-gradient(1px 1px at 640px 180px, #e0e7ff, rgba(0,0,0,0)),
        radial-gradient(1.5px 1.5px at 750px 290px, #ffffff, rgba(0,0,0,0)),
        radial-gradient(2.2px 2.2px at 860px 80px, #f8fafc, rgba(0,0,0,0)),
        radial-gradient(1.2px 1.2px at 930px 210px, #93c5fd, rgba(0,0,0,0)),
        radial-gradient(1.8px 1.8px at 1040px 140px, #ffffff, rgba(0,0,0,0)),
        radial-gradient(1px 1px at 1150px 310px, #cbd5e1, rgba(0,0,0,0)),
        radial-gradient(2px 2px at 1270px 170px, #ffffff, rgba(0,0,0,0)),
        radial-gradient(1.3px 1.3px at 1380px 250px, #e0e7ff, rgba(0,0,0,0));
    background-repeat: repeat;
    background-size: 550px 450px;
    animation: starsTwinkle 4s ease-in-out infinite alternate;
}

@keyframes starsTwinkle {
    0% { opacity: 0.65; }
    50% { opacity: 0.95; }
    100% { opacity: 0.70; }
}

.main .block-container {
    max-width: 740px !important;
    padding-top: 1.5rem !important;
    padding-bottom: 3.5rem !important;
    position: relative;
    z-index: 1;
}

.apple-header {
    text-align: center;
    margin-bottom: 1.6rem;
    padding: 1.2rem 1rem;
}

.logo-badge {
    display: inline-flex;
    align-items: center;
    gap: 8px;
    padding: 6px 16px;
    border-radius: 999px;
    background: rgba(255, 255, 255, 0.06);
    border: 1px solid rgba(255, 255, 255, 0.14);
    backdrop-filter: blur(16px);
    font-size: 0.8rem;
    font-weight: 600;
    letter-spacing: 0.08em;
    color: #e2e8f0;
    text-transform: uppercase;
    box-shadow: 0 4px 20px rgba(0, 0, 0, 0.2);
    margin-bottom: 0.8rem;
}

.logo-badge-dot {
    width: 6px;
    height: 6px;
    border-radius: 50%;
    background: #38bdf8;
    box-shadow: 0 0 10px #38bdf8;
}

.brand-title {
    font-size: 2.8rem;
    font-weight: 800;
    letter-spacing: -0.03em;
    color: #ffffff;
    margin: 0;
    line-height: 1.15;
    text-shadow: 0 0 40px rgba(255, 255, 255, 0.3);
}

.brand-subtitle {
    font-size: 1.05rem;
    color: #94a3b8;
    margin-top: 0.7rem;
    font-weight: 400;
    letter-spacing: -0.01em;
    line-height: 1.55;
}

.glass-card {
    background: rgba(15, 23, 42, 0.65);
    backdrop-filter: blur(28px) saturate(180%);
    -webkit-backdrop-filter: blur(28px) saturate(180%);
    border: 1px solid rgba(255, 255, 255, 0.12);
    border-radius: 24px;
    padding: 1.8rem;
    box-shadow: 0 20px 50px rgba(0, 0, 0, 0.4), inset 0 1px 0 rgba(255, 255, 255, 0.15);
    margin-bottom: 1.2rem;
    position: relative;
    overflow: hidden;
}

.glass-card::before {
    content: "";
    position: absolute;
    top: 0;
    left: 0;
    right: 0;
    height: 1px;
    background: linear-gradient(90deg, transparent, rgba(255, 255, 255, 0.3), transparent);
}

.code-display-wrap {
    text-align: center;
    padding: 1.2rem 0.5rem;
}

.code-boxes {
    display: inline-flex;
    gap: 14px;
    justify-content: center;
    align-items: center;
    margin: 1rem 0;
}

.code-digit {
    width: 70px;
    height: 86px;
    display: flex;
    align-items: center;
    justify-content: center;
    background: rgba(255, 255, 255, 0.08);
    border: 1.5px solid rgba(255, 255, 255, 0.25);
    border-radius: 18px;
    font-family: 'JetBrains Mono', monospace;
    font-size: 3.2rem;
    font-weight: 800;
    color: #ffffff;
    box-shadow: 0 8px 30px rgba(0, 0, 0, 0.35), inset 0 2px 4px rgba(255, 255, 255, 0.2);
    text-shadow: 0 0 18px rgba(56, 189, 248, 0.7);
}

.pill-badge {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 6px 14px;
    border-radius: 999px;
    background: rgba(255, 255, 255, 0.07);
    border: 1px solid rgba(255, 255, 255, 0.12);
    font-size: 0.85rem;
    color: #cbd5e1;
    font-weight: 500;
}

.pill-badge-warning {
    background: rgba(245, 158, 11, 0.15);
    border-color: rgba(245, 158, 11, 0.35);
    color: #fde68a;
}

.pill-badge-success {
    background: rgba(16, 185, 129, 0.15);
    border-color: rgba(16, 185, 129, 0.35);
    color: #a7f3d0;
}

.file-info-box {
    display: flex;
    align-items: center;
    gap: 16px;
    padding: 1.2rem;
    background: rgba(255, 255, 255, 0.04);
    border: 1px solid rgba(255, 255, 255, 0.08);
    border-radius: 18px;
    margin-top: 1rem;
}

.file-icon-box {
    font-size: 2.2rem;
    width: 58px;
    height: 58px;
    display: flex;
    align-items: center;
    justify-content: center;
    background: rgba(255, 255, 255, 0.06);
    border-radius: 14px;
    border: 1px solid rgba(255, 255, 255, 0.1);
}

div[data-testid="stTextInput"] div[data-baseweb="input"],
div[data-testid="stTextInput"] div[data-baseweb="base-input"] {
    background: rgba(15, 23, 42, 0.92) !important;
    background-color: rgba(15, 23, 42, 0.92) !important;
    border: 1.5px solid rgba(148, 163, 184, 0.35) !important;
    border-radius: 14px !important;
    box-shadow: none !important;
}

div[data-testid="stTextInput"] div[data-baseweb="input"]:focus-within,
div[data-testid="stTextInput"] div[data-baseweb="base-input"]:focus-within {
    border-color: #38bdf8 !important;
    box-shadow: 0 0 18px rgba(56, 189, 248, 0.35) !important;
}

div[data-testid="stTextInput"] input {
    background: transparent !important;
    background-color: transparent !important;
    border: none !important;
    color: #f8fafc !important;
    -webkit-text-fill-color: #f8fafc !important;
    caret-color: #38bdf8 !important;
}

div[data-testid="stTextInput"] input::placeholder {
    color: rgba(148, 163, 184, 0.65) !important;
    -webkit-text-fill-color: rgba(148, 163, 184, 0.65) !important;
}

div[data-testid="stTextInput"]:has(input[aria-label="4자리 전송 코드 입력"]) div[data-baseweb="input"],
div[data-testid="stTextInput"]:has(input[aria-label="4자리 전송 코드 입력"]) div[data-baseweb="base-input"] {
    background: rgba(15, 23, 42, 0.95) !important;
    background-color: rgba(15, 23, 42, 0.95) !important;
    border: 2px solid rgba(56, 189, 248, 0.45) !important;
    border-radius: 18px !important;
}

div[data-testid="stTextInput"] input[aria-label="4자리 전송 코드 입력"] {
    text-align: center !important;
    letter-spacing: 16px !important;
    padding: 0.95rem 0.95rem 0.95rem calc(0.95rem + 16px) !important;
    font-size: 2.2rem !important;
    line-height: 1.2 !important;
    font-weight: 800 !important;
    font-family: 'JetBrains Mono', monospace !important;
    color: #ffffff !important;
    -webkit-text-fill-color: #ffffff !important;
    caret-color: #38bdf8 !important;
    text-shadow: 0 0 14px rgba(56, 189, 248, 0.45) !important;
}

div[data-testid="stCustomComponentV1"]:has(iframe[height="0"]),
div.element-container:has(iframe[height="0"]) {
    display: none !important;
    margin: 0 !important;
    padding: 0 !important;
    height: 0 !important;
}

div[data-testid="stElementContainer"]:has(.jet-send-footer) ~ div[data-testid="stElementContainer"]:has(.jet-send-footer),
div.element-container:has(.jet-send-footer) ~ div.element-container:has(.jet-send-footer) {
    display: none !important;
}

.st-key-nav_mode div[data-testid="stButtonGroup"] {
    width: 100% !important;
    display: block !important;
    margin-bottom: 1rem !important;
}

.st-key-nav_mode div[data-baseweb="button-group"] {
    display: flex !important;
    flex-wrap: nowrap !important;
    align-items: stretch !important;
    width: 100% !important;
    gap: 4px !important;
    padding: 5px !important;
    background: rgba(9, 13, 28, 0.92) !important;
    border: 1px solid rgba(255, 255, 255, 0.14) !important;
    border-radius: 999px !important;
    backdrop-filter: blur(24px) saturate(160%) !important;
    -webkit-backdrop-filter: blur(24px) saturate(160%) !important;
    box-shadow: inset 0 2px 8px rgba(0, 0, 0, 0.65), 0 12px 32px rgba(0, 0, 0, 0.45) !important;
}

.st-key-nav_mode div[data-baseweb="button-group"]::after {
    display: none !important;
    content: none !important;
}

.st-key-nav_mode div[data-baseweb="button-group"] > button {
    flex: 1 1 0 !important;
    min-width: 0 !important;
    width: auto !important;
    min-height: 50px !important;
    height: auto !important;
    padding: 0.65rem 1.1rem !important;
    margin: 0 !important;
    border-radius: 999px !important;
    display: inline-flex !important;
    align-items: center !important;
    justify-content: center !important;
    gap: 0 !important;
    white-space: nowrap !important;
    font-size: 0.98rem !important;
    letter-spacing: -0.01em !important;
    transition: all 0.28s cubic-bezier(0.16, 1, 0.3, 1) !important;
    position: relative !important;
    overflow: visible !important;
}

.st-key-nav_mode div[data-testid="stButtonGroup"] {
    width: min(100%, 390px) !important;
    margin: 0 auto 1.2rem auto !important;
    padding: 5px !important;
    border-radius: 999px !important;
    background: rgba(120, 120, 128, .24) !important;
    border: 1px solid rgba(255,255,255,.10) !important;
    box-shadow: inset 0 1px 3px rgba(0,0,0,.28), 0 8px 30px rgba(0,0,0,.18) !important;
    gap: 4px !important;
}
.st-key-nav_mode div[data-testid="stButtonGroup"] > button {
    flex: 1 1 50% !important;
    min-height: 42px !important;
    border-radius: 999px !important;
    border: 1px solid transparent !important;
    background: transparent !important;
    color: rgba(255,255,255,.72) !important;
    box-shadow: none !important;
    font-size: .91rem !important;
    font-weight: 600 !important;
    transition: background .42s cubic-bezier(.2,.8,.2,1), color .3s ease, box-shadow .42s ease, transform .42s ease !important;
}
.st-key-nav_mode div[data-testid="stButtonGroup"] > button p {margin:0!important;white-space:nowrap!important;font-size:.91rem!important;}
.st-key-nav_mode button[data-testid="stBaseButton-segmented_controlActive"] {
    background: linear-gradient(180deg,#fff 0%,#e9edf5 100%) !important;
    color: #10131b !important;
    border-color: rgba(255,255,255,.9) !important;
    box-shadow: 0 2px 9px rgba(0,0,0,.24), inset 0 1px 0 #fff !important;
    text-shadow: none !important;
}
.st-key-nav_mode button[data-testid="stBaseButton-segmented_controlActive"] p {color:#10131b!important;}
.st-key-nav_mode div[data-testid="stButtonGroup"] > button:hover {background:rgba(255,255,255,.10)!important;color:#fff!important;}
.st-key-nav_mode button[data-testid="stBaseButton-segmented_controlActive"]:hover {background:#fff!important;color:#10131b!important;}

.st-key-tab_wrapper {transform-origin:50% 48%!important;will-change:transform,opacity,filter;}
.st-key-tab_wrapper.jet-bh-suck{animation:jetBhSuckIn 1.42s cubic-bezier(.72,.01,.98,.35) forwards!important;}
.st-key-tab_wrapper.jet-bh-emerge{animation:jetBhEmerge .9s cubic-bezier(.16,1,.3,1) forwards!important;}
body.jet-cosmic-transition .main .block-container{animation:jetWholePageSuction 1.42s cubic-bezier(.72,.01,.98,.35) forwards!important;transform-origin:50% 48%;}
body.jet-cosmic-transition .cosmic-nebula{animation:jetNebulaSuction 1.42s ease-in forwards!important;}
@keyframes jetWholePageSuction{
  0%{transform:scale(1) rotate(0) skew(0);filter:blur(0) brightness(1);opacity:1}
  35%{transform:scale(.82) rotate(5deg) skew(-3deg);filter:blur(2px) brightness(.8);opacity:1}
  68%{transform:scale(.34) rotate(-18deg) skew(8deg);filter:blur(12px) brightness(.45);opacity:.8}
  100%{transform:scale(.008) rotate(75deg) skew(22deg);filter:blur(38px) brightness(0);opacity:0}
}
@keyframes jetNebulaSuction{0%{transform:scale(1);opacity:1}100%{transform:scale(.015) rotate(80deg);filter:blur(45px);opacity:0}}
@keyframes jetBhSuckIn{0%{transform:scale(1) rotate(0);opacity:1;filter:blur(0)}38%{transform:scale(.72) rotate(8deg);opacity:.9;filter:blur(3px)}72%{transform:scale(.22) rotate(-24deg);opacity:.65;filter:blur(15px)}100%{transform:scale(.004) rotate(95deg);opacity:0;filter:blur(40px)}}
@keyframes jetBhEmerge{0%{transform:scale(.02) rotate(-30deg);opacity:0;filter:blur(25px)}65%{transform:scale(1.035);opacity:1;filter:blur(0)}100%{transform:scale(1);opacity:1}}
#jet-blackhole-vortex{position:fixed;inset:0;pointer-events:none;z-index:99999;display:flex;align-items:center;justify-content:center;opacity:0;overflow:hidden;transition:opacity .12s linear;}
#jet-blackhole-vortex.active{opacity:1;}
#jet-blackhole-vortex .bh-dark-abyss{position:absolute;inset:-15%;background:radial-gradient(ellipse at center,rgba(0,0,0,.99) 0 17%,rgba(0,0,0,.94) 28%,rgba(1,3,15,.82) 50%,rgba(1,3,15,.25) 78%,transparent 100%);animation:abyssPull 1.5s ease-in forwards;}
#jet-blackhole-vortex .bh-galaxy-spiral{position:absolute;width:230vmax;height:230vmax;opacity:1;filter:drop-shadow(0 0 28px rgba(96,165,250,.7));animation:jetGalaxySwirl 1.5s cubic-bezier(.5,0,.9,.4) forwards;}
#jet-blackhole-vortex .bh-galaxy-dust{position:absolute;width:205vmax;height:205vmax;border-radius:50%;background:conic-gradient(from 0deg,transparent 0deg,rgba(59,130,246,.7) 28deg,rgba(255,255,255,.92) 52deg,rgba(139,92,246,.68) 82deg,transparent 125deg,rgba(56,189,248,.8) 190deg,rgba(255,255,255,.65) 220deg,transparent 285deg,rgba(129,140,248,.8) 330deg,transparent 360deg);mask:radial-gradient(circle,transparent 12%,#000 19%,#000 52%,transparent 73%);filter:blur(12px);animation:jetGalaxySwirl 1.25s linear infinite;}
#jet-blackhole-vortex .bh-black-corona{position:absolute;width:min(66vmin,760px);height:min(66vmin,760px);border-radius:50%;background:radial-gradient(circle,#000 0 53%,rgba(0,0,0,.98) 63%,transparent 74%);box-shadow:0 0 70px 35px rgba(0,0,0,.98),0 0 130px 55px rgba(0,0,0,.9);animation:bhHorizonGrow 1.45s cubic-bezier(.5,0,.85,.35) forwards;}
#jet-blackhole-vortex .bh-singularity{position:absolute;width:min(49vmin,570px);height:min(49vmin,570px);border-radius:50%;background:#000;border:2px solid rgba(220,235,255,.68);box-shadow:0 0 18px 8px rgba(255,255,255,.2),0 0 85px 45px #000,0 0 190px 100px rgba(0,0,0,.98);animation:bhCoreGrow 1.45s cubic-bezier(.5,0,.85,.35) forwards;}
@keyframes jetGalaxySwirl{0%{transform:rotate(0) scale(1.2)}55%{transform:rotate(-430deg) scale(.9)}100%{transform:rotate(-980deg) scale(.015)}}
@keyframes abyssPull{0%{transform:scale(1);opacity:0}15%{opacity:1}100%{transform:scale(.06);opacity:1}}
@keyframes bhHorizonGrow{0%{transform:scale(.12) rotate(0)}55%{transform:scale(1.5) rotate(18deg)}100%{transform:scale(2.7) rotate(42deg)}}
@keyframes bhCoreGrow{0%{transform:scale(.1)}55%{transform:scale(1.18)}100%{transform:scale(2.25)}}

.stButton>button {
    width: 100%;
    border-radius: 16px !important;
    padding: 0.75rem 1.5rem !important;
    font-weight: 600 !important;
    font-size: 1rem !important;
    border: 1px solid rgba(255, 255, 255, 0.2) !important;
    background: linear-gradient(135deg, #2563eb 0%, #7c3aed 100%) !important;
    color: #ffffff !important;
    box-shadow: 0 10px 25px -5px rgba(99, 102, 241, 0.5) !important;
    transition: all 0.25s cubic-bezier(0.16, 1, 0.3, 1) !important;
}

.stButton>button:hover {
    transform: translateY(-2px) !important;
    box-shadow: 0 15px 35px -5px rgba(99, 102, 241, 0.7) !important;
    border-color: rgba(255, 255, 255, 0.35) !important;
}

.stDownloadButton>button {
    width: 100%;
    border-radius: 16px !important;
    padding: 0.9rem 1.5rem !important;
    font-weight: 700 !important;
    font-size: 1.15rem !important;
    background: linear-gradient(135deg, #059669 0%, #10b981 100%) !important;
    color: #ffffff !important;
    border: 1px solid rgba(255, 255, 255, 0.25) !important;
    box-shadow: 0 10px 30px -5px rgba(16, 185, 129, 0.5) !important;
    transition: all 0.25s ease !important;
}

.stDownloadButton>button:hover {
    transform: translateY(-2px) !important;
    box-shadow: 0 16px 40px -5px rgba(16, 185, 129, 0.7) !important;
}

[data-testid="stFileUploader"] {
    background: rgba(255, 255, 255, 0.03) !important;
    border: 1.5px dashed rgba(255, 255, 255, 0.2) !important;
    border-radius: 20px !important;
    padding: 1.5rem !important;
    transition: all 0.2s ease !important;
}

[data-testid="stFileUploader"]:hover {
    border-color: #38bdf8 !important;
    background: rgba(56, 189, 248, 0.04) !important;
}

#MainMenu {visibility: hidden;}
footer {visibility: hidden;}

/* Desktop-matched mobile layout */
@media (max-width: 640px) {
    .main .block-container { max-width: 740px !important; padding: 1rem 1rem 2.5rem !important; }
    .apple-header { padding: 1rem .25rem; margin-bottom: 1rem; }
    .brand-title { font-size: clamp(2rem, 8vw, 2.8rem) !important; letter-spacing: -.035em !important; color: #fff !important; }
    .brand-subtitle { font-size: .95rem !important; line-height: 1.55 !important; }
    .glass-card { padding: 1.25rem !important; border-radius: 21px !important; }
    .st-key-nav_mode div[data-baseweb="button-group"] > button { min-height: 48px !important; padding: .6rem .35rem !important; font-size: .88rem !important; }
    .st-key-nav_mode div[data-baseweb="button-group"] > button p { font-size: .88rem !important; }
}

</style>

<div class="cosmic-nebula">
    <div class="nebula-glow-1"></div>
    <div class="nebula-glow-2"></div>
    <div class="nebula-glow-3"></div>
    <div class="stars-overlay"></div>
    <div class="shooting-star-1"></div>
    <div class="shooting-star-2"></div>
    <div class="shooting-star-3"></div>
</div>
"""

st.markdown(COSMIC_CSS, unsafe_allow_html=True)

# ==========================================
# State Management & URL Parameters
# ==========================================
mode_options = ["파일 보내기 (Send)", "파일 받기 (Receive)"]

# Migrate older session labels after the icon-free switch redesign.
_mode_migration = {
    "🚀 파일 보내기 (Send)": "파일 보내기 (Send)",
    "📥 파일 받기 (Receive)": "파일 받기 (Receive)",
}
for _state_key in ("current_mode", "nav_mode"):
    if st.session_state.get(_state_key) in _mode_migration:
        st.session_state[_state_key] = _mode_migration[st.session_state[_state_key]]

url_code = ""
if "code" in st.query_params:
    raw_code = st.query_params.get("code")
    if raw_code and len(raw_code) == 4 and raw_code.isdigit():
        url_code = raw_code

if "current_mode" not in st.session_state:
    st.session_state.current_mode = "파일 받기 (Receive)" if url_code else "파일 보내기 (Send)"

if url_code and st.session_state.get("_applied_url_code") != url_code:
    st.session_state._applied_url_code = url_code
    st.session_state.current_mode = "파일 받기 (Receive)"
    st.session_state.nav_mode = "파일 받기 (Receive)"
    st.session_state.receive_code_input = url_code

if "nav_mode" not in st.session_state or st.session_state.nav_mode not in mode_options:
    st.session_state.nav_mode = st.session_state.current_mode

if "sent_code" not in st.session_state:
    st.session_state.sent_code = None

if "sent_file_meta" not in st.session_state:
    st.session_state.sent_file_meta = None

if st.session_state.pop("just_launched", False):
    st.toast("파일이 성공적으로 우주에 등록되었습니다! 🚀", icon="🚀")

# ==========================================
# Header
# ==========================================
st.markdown("""<div class="apple-header">
<div class="logo-badge"><span class="logo-badge-dot"></span><span>Zero-Login Secure Transfer</span></div>
<h1 class="brand-title">✦ JET SEND STAR</h1>
<p class="brand-subtitle">우주처럼 빠르고 가벼운 1회용 무로그인 파일 전송<br>USB나 이메일 로그인 없이, <b>4자리 코드</b>나 <b>QR</b>로 발표 컴퓨터에서 즉시 다운로드하세요.</p>
</div>""", unsafe_allow_html=True)

# ==========================================
# Mode Selection (Segmented Control)
# ==========================================
def handle_mode_change():
    picked = st.session_state.get("nav_mode")
    if picked in mode_options:
        st.session_state.current_mode = picked
    else:
        st.session_state.nav_mode = st.session_state.current_mode

st.segmented_control(
    "전송 모드 선택",
    mode_options,
    selection_mode="single",
    key="nav_mode",
    on_change=handle_mode_change,
    label_visibility="collapsed",
)

components.html(
    r"""
    <script>
    (function() {
        const parentWin = window.parent;
        const doc = parentWin.document;

        function buildGalaxySvg() {
            const arms = [];
            const numArms = 5;
            for (let a = 0; a < numArms; a++) {
                const baseAngle = (a * 2 * Math.PI) / numArms;
                let d = "";
                for (let i = 0; i <= 36; i++) {
                    const t = i / 36;
                    const r = 285 * (1 - t * 0.76);
                    const theta = baseAngle + t * Math.PI * 2.15;
                    const x = (Math.cos(theta) * r).toFixed(1);
                    const y = (Math.sin(theta) * r).toFixed(1);
                    d += (i === 0 ? "M " : " L ") + x + " " + y;
                }
                const strokeColor = a % 2 === 0 ? "rgba(203,213,225,0.48)" : "rgba(129,140,248,0.42)";
                arms.push('<path d="' + d + '" fill="none" stroke="' + strokeColor + '" stroke-width="2.2" stroke-linecap="round" stroke-dasharray="6 9" />');

                for (let s = 0; s < 14; s++) {
                    const t = s / 14;
                    const r = 280 * (1 - t * 0.72) + ((s % 3) - 1) * 10;
                    const theta = baseAngle + t * Math.PI * 2.1 + (s % 2 ? 0.08 : -0.06);
                    const sx = (Math.cos(theta) * r).toFixed(1);
                    const sy = (Math.sin(theta) * r).toFixed(1);
                    const rad = (0.9 + (1 - t) * 1.6).toFixed(1);
                    const fill = s % 3 === 0 ? "#e2e8f0" : (s % 3 === 1 ? "#93c5fd" : "#c4b5fd");
                    arms.push('<circle cx="' + sx + '" cy="' + sy + '" r="' + rad + '" fill="' + fill + '" opacity="' + (0.4 + (1 - t) * 0.55).toFixed(2) + '" />');
                }
            }
            return '<svg class="bh-galaxy-spiral" viewBox="-300 -300 600 600" aria-hidden="true">' + arms.join("") + '</svg>';
        }

        function ensureVortexOverlay() {
            let overlay = doc.getElementById("jet-blackhole-vortex");
            if (!overlay && doc.body) {
                overlay = doc.createElement("div");
                overlay.id = "jet-blackhole-vortex";
                doc.body.appendChild(overlay);
            }
            if (overlay && overlay.dataset.vortexVer !== "3") {
                overlay.dataset.vortexVer = "3";
                overlay.innerHTML =
                    '<div class="bh-dark-abyss"></div>' +
                    '<div class="bh-galaxy-dust"></div>' +
                    buildGalaxySvg() +
                    '<div class="bh-black-corona"></div>' +
                    '<div class="bh-singularity"></div>' + '<div class="bh-gravity-lens"></div>';
            }
            return overlay;
        }

        function getCurrentPanelName() {
            if (doc.querySelector(".st-key-send_panel")) return "send";
            if (doc.querySelector(".st-key-receive_panel")) return "receive";
            return "";
        }

        function finishBlackHoleEmerge() {
            clearTimeout(parentWin.__jetBhFallbackTimer);
            const wrapper = doc.querySelector(".st-key-tab_wrapper");
            const overlay = doc.getElementById("jet-blackhole-vortex");
            if (wrapper) {
                wrapper.classList.remove("jet-bh-suck");
                void wrapper.offsetWidth;
                wrapper.classList.add("jet-bh-emerge");
                clearTimeout(parentWin.__jetBhEmergeTimer);
                parentWin.__jetBhEmergeTimer = setTimeout(function() {
                    const w = doc.querySelector(".st-key-tab_wrapper");
                    if (w) w.classList.remove("jet-bh-emerge");
                }, 850);
            }
            if (overlay) {
                clearTimeout(parentWin.__jetBhHideTimer);
                parentWin.__jetBhHideTimer = setTimeout(function() {
                    const ov = doc.getElementById("jet-blackhole-vortex");
                    if (ov) ov.classList.remove("active");
                }, 620);
            }
            doc.body.classList.remove("jet-cosmic-transition");
            parentWin.__jetBhWaitingPanel = false;
            parentWin.__jetBhAnimating = false;
        }

        function bindTabBlackHole() {
            ensureVortexOverlay();
            const group = doc.querySelector('.st-key-nav_mode div[data-testid="stButtonGroup"]');
            if (!group || group.dataset.bhBound === "1") return;
            group.dataset.bhBound = "1";

            group.addEventListener("click", function(e) {
                const btn = e.target && e.target.closest("button");
                if (!btn || !group.contains(btn)) return;

                const isActive =
                    btn.getAttribute("data-testid") === "stBaseButton-segmented_controlActive" ||
                    btn.getAttribute("aria-checked") === "true" ||
                    btn.getAttribute("aria-pressed") === "true";
                if (isActive) return;

                if (btn.dataset.bhBypass === "1") {
                    delete btn.dataset.bhBypass;
                    return;
                }

                e.preventDefault();
                e.stopPropagation();

                if (parentWin.__jetBhAnimating) return;
                parentWin.__jetBhAnimating = true;
                parentWin.__jetBhPrevPanel = getCurrentPanelName();
                parentWin.__jetBhWaitingPanel = true;

                const overlay = ensureVortexOverlay();
                const wrapper = doc.querySelector(".st-key-tab_wrapper");
                if (overlay) overlay.classList.add("active");
                doc.body.classList.add("jet-cosmic-transition");
                if (wrapper) {
                    wrapper.classList.remove("jet-bh-emerge");
                    void wrapper.offsetWidth;
                    wrapper.classList.add("jet-bh-suck");
                }

                const buttons = Array.from(group.querySelectorAll("button"));
                const btnIndex = buttons.indexOf(btn);

                clearTimeout(parentWin.__jetBhFallbackTimer);
                parentWin.__jetBhFallbackTimer = setTimeout(function() {
                    const w = doc.querySelector(".st-key-tab_wrapper");
                    const ov = doc.getElementById("jet-blackhole-vortex");
                    if (w) w.classList.remove("jet-bh-suck", "jet-bh-emerge");
                    if (ov) ov.classList.remove("active");
                    doc.body.classList.remove("jet-cosmic-transition");
                    parentWin.__jetBhWaitingPanel = false;
                    parentWin.__jetBhAnimating = false;
                }, 4200);

                setTimeout(function() {
                    const currentGroup = doc.querySelector('.st-key-nav_mode div[data-testid="stButtonGroup"]');
                    const targetBtn = (currentGroup && btnIndex >= 0)
                        ? currentGroup.querySelectorAll("button")[btnIndex]
                        : btn;
                    if (targetBtn) {
                        targetBtn.dataset.bhBypass = "1";
                        targetBtn.click();
                    } else {
                        finishBlackHoleEmerge();
                    }
                }, 1380);
            }, true);
        }

        function triggerEnter(input) {
            const eventInit = {
                key: "Enter",
                code: "Enter",
                keyCode: 13,
                which: 13,
                bubbles: true,
                cancelable: true
            };
            input.dispatchEvent(new KeyboardEvent("keydown", eventInit));
            input.dispatchEvent(new KeyboardEvent("keypress", eventInit));
            input.dispatchEvent(new KeyboardEvent("keyup", eventInit));
        }

        function bindPinInput() {
            const input = doc.querySelector('input[aria-label="4자리 전송 코드 입력"]');
            if (!input || input.dataset.autoSubmitBound === "1") return;
            input.dataset.autoSubmitBound = "1";

            input.addEventListener("input", function() {
                const val = (input.value || "").trim();
                if (val.length < 4) {
                    input.dataset.lastAutoSubmitted = "";
                    return;
                }
                if (/^\d{4}$/.test(val) && input.dataset.lastAutoSubmitted !== val) {
                    input.dataset.lastAutoSubmitted = val;
                    setTimeout(function() {
                        triggerEnter(input);
                    }, 30);
                }
            });
        }

        function onDomUpdate() {
            bindTabBlackHole();
            bindPinInput();
            if (parentWin.__jetBhWaitingPanel) {
                const nowPanel = getCurrentPanelName();
                if (nowPanel && nowPanel !== parentWin.__jetBhPrevPanel) {
                    finishBlackHoleEmerge();
                }
            }
        }

        onDomUpdate();
        if (!parentWin.__jetSendGlobalObserver) {
            parentWin.__jetSendGlobalObserver = new MutationObserver(onDomUpdate);
            parentWin.__jetSendGlobalObserver.observe(doc.body, { childList: true, subtree: true });
        }
    })();
    </script>
    """,
    height=0,
)

tab_wrapper = st.container(key="tab_wrapper")

with tab_wrapper:
    # ==========================================
    # 1. SEND MODE (파일 보내기)
    # ==========================================
    if st.session_state.current_mode == "파일 보내기 (Send)":
        with st.container(key="send_panel"):
            if st.session_state.sent_code:
                meta = st.session_state.sent_file_meta
                active_code = st.session_state.sent_code

                db_file = get_file_from_db(active_code)
                if not db_file:
                    st.session_state.sent_code = None
                    st.session_state.sent_file_meta = None
                    st.rerun()

                remaining_seconds = max(0, int(meta["expires_at"] - time.time()))
                rem_min = remaining_seconds // 60
                rem_sec = remaining_seconds % 60

                icon, cat_name, _ = get_file_meta_info(meta["filename"])
                detected_base_url, is_public_url = get_app_base_url()
                custom_base = st.session_state.get("custom_base_url", "").strip().rstrip("/")
                if custom_base:
                    if not custom_base.startswith(("http://", "https://")):
                        custom_base = f"https://{custom_base}"
                    active_base_url = custom_base
                    custom_host = urlparse(custom_base).hostname or ""
                    is_public_url = not is_local_or_private_host(custom_host)
                else:
                    active_base_url = detected_base_url

                transfer_url = f"{active_base_url}/?code={active_code}"
                qr_bytes = generate_qr_image(transfer_url)

                safe_filename = html.escape(meta["filename"])
                safe_icon = html.escape(icon)
                safe_cat = html.escape(cat_name)
                safe_size = html.escape(format_size(meta["filesize"]))

                st.markdown(f"""<div class="glass-card">
<div style="text-align: center;">
<span class="pill-badge pill-badge-success">✨ 우주 전송 준비 완료</span>
<h2 style="font-size: 1.6rem; margin: 0.8rem 0 0.3rem 0; color: #ffffff;">4자리 전송 코드 발급</h2>
<p style="color: #94a3b8; font-size: 0.95rem; margin-bottom: 0.8rem;">수신자 컴퓨터에서 아래 4자리 코드를 입력하거나 스마트폰 QR로 즉시 다운로드하세요.</p>
</div>
<div class="code-display-wrap">
<div class="code-boxes">
<div class="code-digit">{active_code[0]}</div>
<div class="code-digit">{active_code[1]}</div>
<div class="code-digit">{active_code[2]}</div>
<div class="code-digit">{active_code[3]}</div>
</div>
<div style="margin-top: 0.5rem;">
<span class="pill-badge pill-badge-warning">⏱️ 만료까지 남은 시간: {rem_min:02d}분 {rem_sec:02d}초</span>
</div>
</div>
<div class="file-info-box">
<div class="file-icon-box">{safe_icon}</div>
<div style="flex: 1; overflow: hidden;">
<div style="font-weight: 600; color: #f8fafc; font-size: 1.05rem; text-overflow: ellipsis; white-space: nowrap; overflow: hidden;">{safe_filename}</div>
<div style="color: #94a3b8; font-size: 0.85rem; margin-top: 3px;">{safe_cat} • {safe_size} • {meta["duration"]}분 유효</div>
</div>
</div>
</div>""", unsafe_allow_html=True)

                col_qr, col_info = st.columns([1, 1], gap="medium")

                with col_qr:
                    st.markdown("""<div style="text-align: center; margin-bottom: 0.5rem; color: #cbd5e1; font-weight: 500; font-size: 0.9rem;">📱 모바일 / 발표 PC 카메라 스캔</div>""", unsafe_allow_html=True)
                    st.image(qr_bytes, caption="QR 코드로 빠른 접속", use_container_width=True)

                with col_info:
                    st.markdown("""<div style="padding-top: 0.8rem;"><div style="font-weight: 600; color: #e2e8f0; font-size: 0.95rem; margin-bottom: 0.5rem;">🔗 발표 PC 다이렉트 링크</div></div>""", unsafe_allow_html=True)
                    st.code(transfer_url, language="bash")
                    if is_public_url:
                        st.caption("🌐 공개 인터넷 주소가 적용되어 외부 모바일/PC에서도 QR 스캔으로 바로 접속할 수 있습니다.")
                    else:
                        st.warning(
                            "⚠️ 현재 **로컬 전용 주소**입니다. 스마트폰(LTE/5G)이나 외부 네트워크에서는 '인터넷 없음/연결 불가'가 뜰 수 있습니다. "
                            "외부에서 QR로 받으려면 인터넷에 배포된 주소로 접속하거나 아래에서 공개 URL을 입력해 주세요."
                        )
                        st.caption(f"로컬 PC 테스트 링크: http://localhost:8501/?code={active_code}")

                    with st.expander("🌐 QR / 다이렉트 링크 도메인 직접 변경 (선택)", expanded=False):
                        st.text_input(
                            "공개 배포 URL 입력 (예: https://jetsendstar.streamlit.app)",
                            key="custom_base_url",
                            placeholder="https://jetsendstar.streamlit.app",
                            help="입력 후 Enter를 누르면 QR 코드와 다이렉트 링크가 해당 주소로 즉시 재생성됩니다.",
                        )

                    st.markdown("<br>", unsafe_allow_html=True)
                    if st.button("🗑️ 전송 취소 및 즉시 파기", use_container_width=True, key="btn_cancel_destroy"):
                        delete_file_from_db(active_code)
                        st.session_state.sent_code = None
                        st.session_state.sent_file_meta = None
                        show_destruction_burst()
                        st.toast("파일이 영구적으로 파기되었습니다.", icon="🗑️")
                        time.sleep(0.3)
                        st.rerun()

                st.markdown("<br>", unsafe_allow_html=True)
                if st.button("🚀 다른 새 파일 전송하기", use_container_width=True, key="btn_send_another"):
                    st.session_state.sent_code = None
                    st.session_state.sent_file_meta = None
                    st.rerun()

            else:
                st.markdown("""<div class="glass-card">
<h3 style="font-size: 1.3rem; margin-top: 0; margin-bottom: 0.5rem; color: #ffffff;">📤 보낼 파일 선택</h3>
<p style="color: #94a3b8; font-size: 0.9rem; margin-bottom: 1.2rem;">프레젠테이션 PPT, PDF, 압축파일, 이미지 등 어떤 파일이든 드래그하여 놓으세요.</p>
</div>""", unsafe_allow_html=True)

                uploaded_files = st.file_uploader(
                    "파일을 드래그하거나 클릭하여 업로드",
                    type=None,
                    accept_multiple_files=True,
                    help="여러 파일 첨부 가능 · 전체 최대 1GB",
                    label_visibility="collapsed",
                    key="file_uploader",
                    max_upload_size=1024,
                )

                if uploaded_files:
                    total_upload_bytes = sum(f.size for f in uploaded_files)
                    over_limit = total_upload_bytes > 1024 * 1024 * 1024
                    st.markdown("<div class=\"file-info-box\" style=\"display:block;margin-bottom:1.2rem;\">", unsafe_allow_html=True)
                    st.markdown(f"**{len(uploaded_files)}개 파일 선택됨** · {format_size(total_upload_bytes)} / 1GB", unsafe_allow_html=True)
                    for selected in uploaded_files:
                        st.markdown(
                            f"<div style='color:#cbd5e1;font-size:.88rem;padding:3px 0;overflow-wrap:anywhere'>"
                            f"{html.escape(selected.name)} <span style='color:#94a3b8'>· {format_size(selected.size)}</span></div>",
                            unsafe_allow_html=True,
                        )
                    st.markdown("</div>", unsafe_allow_html=True)
                    if over_limit:
                        st.error("선택한 파일의 전체 용량이 1GB를 초과합니다.")

                    st.markdown("""<div style="color: #e2e8f0; font-size: 0.95rem; font-weight: 600; margin-bottom: 0.5rem;">⚙️ 보안 및 유효 시간 설정</div>""", unsafe_allow_html=True)

                    duration_choice = st.radio(
                        "보관 유효 시간",
                        options=[10, 5, 30, 60],
                        format_func=lambda x: {
                            5: "⚡ 5분 (초단기 보안 전송)",
                            10: "⭐ 10분 (발표 시작 전 권장)",
                            30: "⏱️ 30분 (강의 / 세미나용)",
                            60: "⏳ 1시간 (장시간 회의)",
                        }[x],
                        index=0,
                        horizontal=True,
                        label_visibility="collapsed",
                        key="duration_choice",
                    )

                    burn_choice = st.checkbox(
                        "🔥 1회 다운로드 즉시 영구 파기 (공공장소 PC 보안 극대화)",
                        value=False,
                        help="수신자가 파일을 1회 다운로드 완료하는 즉시 서버와 DB에서 영구 삭제됩니다.",
                        key="burn_choice",
                    )

                    st.markdown("<br>", unsafe_allow_html=True)

                    if st.button("✦ 우주로 초고속 발사 (코드 & QR 생성)", use_container_width=True, key="btn_launch", disabled=over_limit):
                        with st.spinner("우주 전송 채널 암호화 및 4자리 코드 생성 중..."):
                            if len(uploaded_files) == 1:
                                transfer_name = uploaded_files[0].name
                                file_bytes = uploaded_files[0].getvalue()
                                transfer_type = uploaded_files[0].type or "application/octet-stream"
                            else:
                                archive_buffer = io.BytesIO()
                                with zipfile.ZipFile(archive_buffer, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=3) as archive:
                                    for item in uploaded_files:
                                        archive.writestr(item.name, item.getvalue())
                                file_bytes = archive_buffer.getvalue()
                                transfer_name = "JetSendStar_files.zip"
                                transfer_type = "application/zip"
                            code = generate_unique_code()
                            expires_at = save_file_to_db(
                                code=code,
                                filename=transfer_name,
                                filesize=len(file_bytes),
                                filetype=transfer_type,
                                data_bytes=file_bytes,
                                duration_minutes=duration_choice,
                                burn=burn_choice,
                            )

                            st.session_state.sent_code = code
                            st.session_state.sent_file_meta = {
                                "filename": transfer_name,
                                "filesize": len(file_bytes),
                                "duration": duration_choice,
                                "expires_at": expires_at,
                                "burn": burn_choice,
                            }
                            st.session_state.just_launched = True
                            st.rerun()

    # ==========================================
    # 2. RECEIVE MODE (파일 받기)
    # ==========================================
    elif st.session_state.current_mode == "파일 받기 (Receive)":
        with st.container(key="receive_panel"):
            st.markdown("""<div class="glass-card">
<h3 style="font-size: 1.3rem; margin-top: 0; margin-bottom: 0.5rem; color: #ffffff;">📥 파일 수신 (로그인 없음)</h3>
<p style="color: #94a3b8; font-size: 0.9rem; margin-bottom: 1.2rem;">전송자가 알려준 <b>4자리 숫자 코드</b>를 입력하여 즉시 안전하게 다운로드하세요.</p>
</div>""", unsafe_allow_html=True)

            if "receive_code_input" not in st.session_state:
                st.session_state.receive_code_input = url_code if url_code else ""

            code_input = st.text_input(
                "4자리 전송 코드 입력",
                max_chars=4,
                placeholder="----",
                help="숫자 4자리를 입력하면 엔터 없이 자동으로 조회됩니다",
                key="receive_code_input",
            )

            target_code = code_input.strip()

            if target_code and len(target_code) == 4 and target_code.isdigit():
                file_record = get_file_from_db(target_code)

                if file_record:
                    rem_sec = max(0, int(file_record["expires_at"] - time.time()))
                    rem_m = rem_sec // 60
                    rem_s = rem_sec % 60

                    icon, cat_name, _ = get_file_meta_info(file_record["filename"])
                    safe_recv_filename = html.escape(file_record["filename"])
                    safe_icon = html.escape(icon)
                    safe_cat = html.escape(cat_name)
                    safe_size = html.escape(format_size(file_record["filesize"]))
                    burn_tag = "🔥 1회 다운로드 즉시 파기 파일" if file_record["burn_after_download"] else "⏳ 시간 만료 시 자동 파기"

                    st.markdown(f"""<div class="glass-card" style="border-color: rgba(56, 189, 248, 0.35);">
<div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 1rem;">
<span class="pill-badge pill-badge-success">✅ 파일 발견</span>
<span class="pill-badge pill-badge-warning">⏱️ {rem_m:02d}분 {rem_s:02d}초 후 만료</span>
</div>
<div class="file-info-box" style="margin-top: 0.5rem;">
<div class="file-icon-box">{safe_icon}</div>
<div style="flex: 1; overflow: hidden;">
<div style="font-weight: 700; color: #ffffff; font-size: 1.2rem; text-overflow: ellipsis; white-space: nowrap; overflow: hidden;">{safe_recv_filename}</div>
<div style="color: #94a3b8; font-size: 0.9rem; margin-top: 4px;">{safe_cat} • <b>{safe_size}</b></div>
</div>
</div>
<div style="margin-top: 1rem; font-size: 0.85rem; color: #cbd5e1; display: flex; align-items: center; gap: 8px;">
<span>🛡️ {burn_tag}</span>
<span>•</span>
<span>다운로드 횟수: {file_record["downloads_count"]}회</span>
</div>
</div>""", unsafe_allow_html=True)

                    download_clicked = st.download_button(
                        label=f"⬇️ '{file_record['filename']}' 다운로드 시작",
                        data=file_record["data"],
                        file_name=file_record["filename"],
                        mime=file_record["filetype"],
                        use_container_width=True,
                        key=f"dl_{target_code}",
                    )

                    if download_clicked:
                        record_download_in_db(target_code)
                        if file_record["burn_after_download"]:
                            show_destruction_burst()
                            st.success("다운로드가 완료되었으며, 보안 설정에 따라 파일이 즉시 파기되었습니다.")
                        else:
                            st.balloons()
                            st.success("🎉 다운로드가 시작되었습니다! 성공적인 프레젠테이션 되세요.")

                else:
                    safe_target_code = html.escape(target_code)
                    st.markdown(f"""<div class="glass-card" style="border-color: rgba(239, 68, 68, 0.4); text-align: center;">
<div style="font-size: 2.5rem; margin-bottom: 0.5rem;">🌌</div>
<h4 style="color: #f87171; margin-top: 0; font-size: 1.15rem;">파일을 찾을 수 없습니다</h4>
<p style="color: #94a3b8; font-size: 0.9rem; margin: 0.5rem 0 0 0;">코드 [<b>{safe_target_code}</b>]에 해당하는 파일이 없거나, 유효시간이 만료되어 우주 너머로 안전하게 파기되었습니다.<br>4자리 코드를 다시 확인해 주세요.</p>
</div>""", unsafe_allow_html=True)

            elif target_code and len(target_code) < 4:
                st.info("💡 4자리 숫자를 모두 입력하시면 자동으로 파일이 조회됩니다.")

# ==========================================
# Footer
# ==========================================
footer_container = st.container(key="app_footer_container")
with footer_container:
    st.markdown("""<div class="jet-send-footer" style="text-align: center; margin-top: 3.5rem; padding-top: 1.5rem; border-top: 1px solid rgba(255, 255, 255, 0.08); color: #64748b; font-size: 0.8rem; letter-spacing: -0.01em;">
Jet Send Star © 2026 • Designed by SANG EUN YU
</div>""", unsafe_allow_html=True)
