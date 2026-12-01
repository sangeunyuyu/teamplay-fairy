import streamlit as st
import streamlit.components.v1 as components
import sqlite3
import random
import time
import io
import json
import html
import secrets
import zipfile
import socket
import ipaddress
from urllib.parse import urlparse
import qrcode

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
# Database Operations (SQLite3) - 멀티 파일 전송 지원
#   transfers      : 4자리 코드 1개 = 전송 1건 (만료/파기 설정 포함)
#   transfer_files : 전송 1건에 속한 파일들 (최대 합계 500MB)
# ==========================================
MAX_TOTAL_MB = 500
MAX_TOTAL_BYTES = MAX_TOTAL_MB * 1024 * 1024

def _connect():
    conn = sqlite3.connect(DB_PATH, timeout=10.0)
    conn.execute("PRAGMA foreign_keys = ON")
    return conn

def init_db():
    conn = _connect()
    cursor = conn.cursor()
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS transfers (
            code TEXT PRIMARY KEY,
            file_count INTEGER NOT NULL,
            total_size INTEGER NOT NULL,
            created_at REAL NOT NULL,
            expires_at REAL NOT NULL,
            burn_after_download INTEGER DEFAULT 0,
            downloads_count INTEGER DEFAULT 0
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS transfer_files (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT NOT NULL,
            filename TEXT NOT NULL,
            filesize INTEGER NOT NULL,
            filetype TEXT NOT NULL,
            data BLOB NOT NULL,
            FOREIGN KEY (code) REFERENCES transfers(code) ON DELETE CASCADE
        )
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_transfer_files_code ON transfer_files(code)")

    # 이전 버전(단일 파일) 테이블이 남아 있으면 아직 유효한 전송만 옮기고 정리
    legacy = cursor.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='files'"
    ).fetchone()
    if legacy:
        rows = cursor.execute(
            "SELECT code, filename, filesize, filetype, data, created_at, expires_at, "
            "burn_after_download, downloads_count FROM files WHERE expires_at >= ?",
            (time.time(),),
        ).fetchall()
        for code, filename, filesize, filetype, data, created_at, expires_at, burn, dl in rows:
            cursor.execute(
                "INSERT OR IGNORE INTO transfers (code, file_count, total_size, created_at, expires_at, "
                "burn_after_download, downloads_count) VALUES (?, 1, ?, ?, ?, ?, ?)",
                (code, filesize, created_at, expires_at, burn, dl),
            )
            if cursor.rowcount:
                cursor.execute(
                    "INSERT INTO transfer_files (code, filename, filesize, filetype, data) VALUES (?, ?, ?, ?, ?)",
                    (code, filename, filesize, filetype, data),
                )
        cursor.execute("DROP TABLE files")
    conn.commit()
    conn.close()

def cleanup_expired():
    try:
        now = time.time()
        conn = _connect()
        cursor = conn.cursor()
        cursor.execute(
            "DELETE FROM transfer_files WHERE code IN (SELECT code FROM transfers WHERE expires_at < ?)",
            (now,),
        )
        cursor.execute("DELETE FROM transfers WHERE expires_at < ?", (now,))
        conn.commit()
        conn.close()
    except Exception:
        pass

def generate_unique_code():
    cleanup_expired()
    conn = _connect()
    used = {row[0] for row in conn.execute("SELECT code FROM transfers")}
    conn.close()
    free = [str(n) for n in range(1000, 10000) if str(n) not in used]
    if not free:
        raise RuntimeError("사용 가능한 4자리 코드가 모두 소진되었습니다. 잠시 후 다시 시도해 주세요.")
    return secrets.choice(free)

def save_transfer_to_db(code, uploaded_files, duration_minutes, burn=False):
    """여러 개의 업로드 파일을 하나의 코드(전송 1건)로 저장합니다."""
    cleanup_expired()
    now = time.time()
    expires_at = now + (duration_minutes * 60)
    total_size = sum(f.size for f in uploaded_files)
    conn = _connect()
    try:
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO transfers (code, file_count, total_size, created_at, expires_at, "
            "burn_after_download, downloads_count) VALUES (?, ?, ?, ?, ?, ?, 0)",
            (code, len(uploaded_files), total_size, now, expires_at, 1 if burn else 0),
        )
        for f in uploaded_files:
            cursor.execute(
                "INSERT INTO transfer_files (code, filename, filesize, filetype, data) VALUES (?, ?, ?, ?, ?)",
                (code, f.name, f.size, f.type or "application/octet-stream", f.getvalue()),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return expires_at

def delete_transfer_from_db(code):
    try:
        conn = _connect()
        cursor = conn.cursor()
        cursor.execute("DELETE FROM transfer_files WHERE code = ?", (code,))
        cursor.execute("DELETE FROM transfers WHERE code = ?", (code,))
        conn.commit()
        conn.close()
    except Exception:
        pass

def get_transfer_from_db(code):
    """전송 1건의 정보와 파일 목록(데이터 제외)을 돌려줍니다."""
    cleanup_expired()
    now = time.time()
    conn = _connect()
    cursor = conn.cursor()
    row = cursor.execute(
        "SELECT code, file_count, total_size, created_at, expires_at, burn_after_download, downloads_count "
        "FROM transfers WHERE code = ?",
        (code,),
    ).fetchone()
    if not row:
        conn.close()
        return None
    if row[4] < now:
        conn.close()
        delete_transfer_from_db(code)
        return None
    files = [
        {"id": r[0], "filename": r[1], "filesize": r[2], "filetype": r[3]}
        for r in cursor.execute(
            "SELECT id, filename, filesize, filetype FROM transfer_files WHERE code = ? ORDER BY id",
            (code,),
        )
    ]
    conn.close()
    return {
        "code": row[0],
        "file_count": row[1],
        "total_size": row[2],
        "created_at": row[3],
        "expires_at": row[4],
        "burn_after_download": bool(row[5]),
        "downloads_count": row[6],
        "files": files,
    }

def get_file_blob(code, file_id):
    conn = _connect()
    row = conn.execute(
        "SELECT data FROM transfer_files WHERE id = ? AND code = ?", (file_id, code)
    ).fetchone()
    conn.close()
    return row[0] if row else None

def unique_archive_name(filename, used):
    base = filename.replace("\\", "/").split("/")[-1].strip() or "file"
    name = base
    n = 1
    while name.lower() in used:
        stem, dot, ext = base.rpartition(".")
        name = f"{stem} ({n}).{ext}" if (dot and stem) else f"{base} ({n})"
        n += 1
    used.add(name.lower())
    return name

def build_zip_bytes(code):
    """전송 1건의 모든 파일을 ZIP 하나로 묶습니다 (이미 압축된 파일이 많아 무압축 저장)."""
    buf = io.BytesIO()
    used = set()
    conn = _connect()
    try:
        entries = conn.execute(
            "SELECT id, filename FROM transfer_files WHERE code = ? ORDER BY id", (code,)
        ).fetchall()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as zf:
            for file_id, filename in entries:
                row = conn.execute("SELECT data FROM transfer_files WHERE id = ?", (file_id,)).fetchone()
                if row:
                    zf.writestr(unique_archive_name(filename, used), row[0])
    finally:
        conn.close()
    return buf.getvalue()

def record_download_in_db(code):
    try:
        conn = _connect()
        cursor = conn.cursor()
        cursor.execute("SELECT burn_after_download FROM transfers WHERE code = ?", (code,))
        row = cursor.fetchone()
        if row:
            if bool(row[0]):
                cursor.execute("DELETE FROM transfer_files WHERE code = ?", (code,))
                cursor.execute("DELETE FROM transfers WHERE code = ?", (code,))
            else:
                cursor.execute("UPDATE transfers SET downloads_count = downloads_count + 1 WHERE code = ?", (code,))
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
    """1회용 파일이 파기될 때 화면 전체에 폭발 연출을 재생합니다 (엔진은 상단 스크립트에서 주입)."""
    nonce = f"{time.time():.6f}"
    components.html("""
    <script>/* __NONCE__ */
    (function(){
      var p = window.parent, tries = 0;
      function go(){
        if (p.__jetFx && p.__jetFx.explode) { p.__jetFx.explode(); }
        else if (tries++ < 15) { setTimeout(go, 120); }
      }
      go();
    })();
    </script>
    """.replace("__NONCE__", nonce), height=0)

def render_file_rows_html(files, max_rows=6):
    """파일 목록을 한 줄 HTML 문자열로 만듭니다 (files: filename, filesize 키를 가진 dict 리스트)."""
    rows = []
    for f in files[:max_rows]:
        icon, _, _ = get_file_meta_info(f["filename"])
        rows.append(
            '<div class="file-row">'
            f'<span class="file-row-icon">{html.escape(icon)}</span>'
            f'<span class="file-row-name">{html.escape(f["filename"])}</span>'
            f'<span class="file-row-size">{html.escape(format_size(f["filesize"]))}</span>'
            '</div>'
        )
    extra = len(files) - max_rows
    if extra > 0:
        rows.append(f'<div class="file-row file-row-more">… 외 {extra}개 파일</div>')
    return '<div class="file-list">' + "".join(rows) + '</div>'

def get_zip_cached(code, created_at):
    """같은 전송은 ZIP을 한 번만 만들어 세션에 재사용합니다 (세션당 1건만 보관)."""
    cache = st.session_state.get("_zip_cache")
    if cache and cache["key"] == (code, created_at):
        return cache["data"]
    data = build_zip_bytes(code)
    st.session_state["_zip_cache"] = {"key": (code, created_at), "data": data}
    return data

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
    color: #f8fafc !important;
}
/* Streamlit 기본 어두운 글자색 강제 덮어쓰기 */
.stApp, .stApp p, .stApp span, .stApp label, .stApp div, .stMarkdown, [data-testid="stMarkdownContainer"] {
    color: #f8fafc !important;
}
.stApp p, [data-testid="stMarkdownContainer"] p {
    color: #94a3b8 !important;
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
    top: -30%;
    left: -30%;
    width: 160%;
    height: 160%;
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

/* ==========================================
   Mode switch — Apple Settings style toggle
   ========================================== */
.st-key-nav_mode {
    display: flex !important;
    justify-content: center !important;
    margin-bottom: 1.4rem !important;
}
.st-key-nav_mode div[data-testid="stButtonGroup"] {
    width: auto !important;
    max-width: 320px !important;
    display: block !important;
    margin: 0 auto !important;
}
.st-key-nav_mode div[data-baseweb="button-group"] {
    position: relative !important;
    isolation: isolate;
    display: flex !important;
    flex-wrap: nowrap !important;
    align-items: stretch !important;
    width: 280px !important;
    max-width: 100% !important;
    gap: 0 !important;
    padding: 4px !important;
    background: rgba(9, 13, 28, 0.95) !important;
    border: 1px solid rgba(255, 255, 255, 0.12) !important;
    border-radius: 999px !important;
    backdrop-filter: blur(24px) saturate(160%) !important;
    -webkit-backdrop-filter: blur(24px) saturate(160%) !important;
    box-shadow: inset 0 2px 6px rgba(0, 0, 0, 0.55), 0 8px 24px rgba(0, 0, 0, 0.35) !important;
}
.st-key-nav_mode div[data-baseweb="button-group"]::after {
    content: "" !important;
    display: block !important;
    position: absolute;
    z-index: 0;
    top: 4px;
    bottom: 4px;
    left: 4px;
    width: calc((100% - 8px) / 2);
    border-radius: 999px;
    background: linear-gradient(180deg, #34d399 0%, #10b981 45%, #059669 100%);
    border: 1px solid rgba(167, 243, 208, 0.45);
    box-shadow:
        0 2px 12px rgba(16, 185, 129, 0.5),
        0 0 10px rgba(52, 211, 153, 0.25),
        inset 0 1px 0 rgba(255, 255, 255, 0.5);
    transform: translateX(0);
    transition: transform 0.48s cubic-bezier(0.34, 1.4, 0.64, 1);
    will-change: transform;
    pointer-events: none;
}
.st-key-nav_mode div[data-baseweb="button-group"]:has(> button:nth-of-type(2)[data-testid="stBaseButton-segmented_controlActive"])::after {
    transform: translateX(100%);
}
.st-key-nav_mode div[data-testid="stButtonGroup"][data-jet-pos="0"] div[data-baseweb="button-group"]::after {
    transform: translateX(0) !important;
}
.st-key-nav_mode div[data-testid="stButtonGroup"][data-jet-pos="1"] div[data-baseweb="button-group"]::after {
    transform: translateX(100%) !important;
}
.st-key-nav_mode div[data-baseweb="button-group"] > button {
    flex: 1 1 0 !important;
    min-width: 0 !important;
    width: auto !important;
    min-height: 42px !important;
    height: auto !important;
    padding: 0.55rem 1rem !important;
    margin: 0 !important;
    border-radius: 999px !important;
    display: inline-flex !important;
    align-items: center !important;
    justify-content: center !important;
    white-space: nowrap !important;
    font-size: 0.95rem !important;
    letter-spacing: -0.01em !important;
    position: relative !important;
    z-index: 1;
    transition: color 0.3s ease, text-shadow 0.3s ease !important;
}
.st-key-nav_mode div[data-baseweb="button-group"] > button [data-testid="stMarkdownContainer"],
.st-key-nav_mode div[data-baseweb="button-group"] > button p {
    margin: 0 !important;
    padding: 0 !important;
    display: inline-flex !important;
    align-items: center !important;
    white-space: nowrap !important;
    line-height: 1.2 !important;
    font-size: 0.95rem !important;
    font-weight: inherit !important;
}
.st-key-nav_mode button[data-testid="stBaseButton-segmented_control"] {
    background: transparent !important;
    color: #64748b !important;
    font-weight: 500 !important;
    border: none !important;
    box-shadow: none !important;
}
.st-key-nav_mode button[data-testid="stBaseButton-segmented_control"]::before,
.st-key-nav_mode button[data-testid="stBaseButton-segmented_controlActive"]::before {
    content: none !important;
    display: none !important;
}
.st-key-nav_mode button[data-testid="stBaseButton-segmented_control"]:hover {
    background: transparent !important;
    color: #94a3b8 !important;
}
.st-key-nav_mode button[data-testid="stBaseButton-segmented_controlActive"] {
    background: transparent !important;
    color: #ffffff !important;
    font-weight: 700 !important;
    border: none !important;
    box-shadow: none !important;
    text-shadow: 0 1px 2px rgba(0, 0, 0, 0.3) !important;
}
.st-key-nav_mode button:focus,
.st-key-nav_mode button:focus-visible,
.st-key-nav_mode div[data-baseweb="button-group"]:focus {
    outline: none !important;
    box-shadow: none !important;
}
@media (prefers-reduced-motion: reduce) {
    .st-key-nav_mode div[data-baseweb="button-group"]::after { transition: none; }
}


/* 블랙홀 FX용 segmented 숨김 — 화면에는 단일 버튼만 */
.st-key-nav_mode {
    position: absolute !important;
    width: 1px !important;
    height: 1px !important;
    overflow: hidden !important;
    opacity: 0 !important;
    pointer-events: none !important;
    margin: 0 !important;
    padding: 0 !important;
}
.jet-mode-one-btn {
    display: flex !important;
    justify-content: center !important;
    margin: 0 auto 1.25rem auto !important;
}
.jet-mode-one-btn div[data-testid="stButton"] {
    width: auto !important;
}
.jet-mode-one-btn div[data-testid="stButton"] > button {
    width: auto !important;
    min-width: 148px !important;
    padding: 0.6rem 1.75rem !important;
    border-radius: 999px !important;
    font-weight: 700 !important;
    font-size: 0.98rem !important;
    letter-spacing: 0.03em !important;
    background: rgba(15, 23, 42, 0.9) !important;
    border: 1px solid rgba(255, 255, 255, 0.2) !important;
    color: #f1f5f9 !important;
    box-shadow: 0 8px 24px rgba(0, 0, 0, 0.4), inset 0 1px 0 rgba(255, 255, 255, 0.1) !important;
}
.jet-mode-one-btn div[data-testid="stButton"] > button:hover {
    border-color: rgba(52, 211, 153, 0.55) !important;
    color: #fff !important;
    box-shadow: 0 12px 30px rgba(16, 185, 129, 0.35), 0 0 22px rgba(52, 211, 153, 0.22) !important;
    transform: translateY(-1px) !important;
}

/* ==========================================
   Black hole 전환 연출 (캔버스는 JS가 그림)
   ========================================== */
#jet-blackhole-vortex {
    position: fixed;
    inset: 0;
    pointer-events: none;
    z-index: 9999;
    opacity: 0;
    transition: opacity 0.25s ease;
}

#jet-blackhole-vortex.active {
    opacity: 1;
}

#jet-blackhole-vortex canvas {
    position: absolute;
    inset: 0;
    width: 100%;
    height: 100%;
}

#jet-fx-boom {
    position: fixed;
    inset: 0;
    width: 100vw;
    height: 100vh;
    pointer-events: none;
    z-index: 100000;
}

/* 콘텐츠가 소용돌이치며 블랙홀 중심으로 빨려 들어감 */
body.jet-fx-suck .apple-header,
body.jet-fx-suck .st-key-tab_wrapper,
body.jet-fx-suck .jet-send-footer {
    transform-origin: var(--bh-ox, 50%) var(--bh-oy, 50%) !important;
    animation: jetPageSuck 0.72s cubic-bezier(0.55, 0.05, 0.85, 0.35) forwards !important;
    will-change: transform, opacity, filter;
}

body.jet-fx-emerge .apple-header,
body.jet-fx-emerge .st-key-tab_wrapper,
body.jet-fx-emerge .jet-send-footer {
    transform-origin: var(--bh-ox, 50%) var(--bh-oy, 50%) !important;
    animation: jetPageEmerge 0.78s cubic-bezier(0.16, 1, 0.3, 1) both !important;
}

@keyframes jetPageSuck {
    0%   { transform: scale(1) rotate(0deg); opacity: 1; filter: blur(0) brightness(1); }
    45%  { transform: scale(0.6) rotate(-14deg) skewX(4deg); opacity: 0.8; filter: blur(2px) brightness(0.9); }
    100% { transform: scale(0.015) rotate(-85deg) skewX(12deg); opacity: 0; filter: blur(14px) brightness(0.4); }
}

@keyframes jetPageEmerge {
    0%   { transform: scale(0.015) rotate(70deg) skewX(-10deg); opacity: 0; filter: blur(14px) brightness(1.8); }
    55%  { transform: scale(1.03) rotate(-3deg); opacity: 1; filter: blur(0.5px) brightness(1.15); }
    100% { transform: scale(1) rotate(0deg); opacity: 1; filter: none; }
}

/* 배경(별, 성운)도 함께 빨려 들어감 */
body.jet-fx-suck .stars-overlay {
    animation: jetStarsSuck 0.85s cubic-bezier(0.55, 0.05, 0.9, 0.4) forwards !important;
}
body.jet-fx-emerge .stars-overlay {
    animation: jetStarsEmerge 0.85s ease-out both !important;
}
body.jet-fx-suck .cosmic-nebula {
    animation: jetNebDim 0.8s ease-in forwards !important;
}
body.jet-fx-emerge .cosmic-nebula {
    animation: jetNebBright 0.85s ease-out both !important;
}
@keyframes jetStarsSuck {
    to { transform: scale(0.55) rotate(-38deg); opacity: 0; filter: blur(3px); }
}
@keyframes jetStarsEmerge {
    from { transform: scale(1.5) rotate(30deg); opacity: 0; }
    to   { transform: none; opacity: 0.9; }
}
@keyframes jetNebDim { to { opacity: 0.12; } }
@keyframes jetNebBright { from { opacity: 0.12; } to { opacity: 1; } }

/* ==========================================
   폭탄 연출: 전송 취소 / 1회 파기
   ========================================== */
.st-key-send_panel.jet-blast-away,
.st-key-receive_panel.jet-blast-away {
    animation: jetBlastAway 0.56s cubic-bezier(0.15, 0.8, 0.25, 1) forwards !important;
}
.st-key-send_panel.jet-blast-return,
.st-key-receive_panel.jet-blast-return {
    animation: jetBlastReturn 0.62s cubic-bezier(0.16, 1, 0.3, 1) both !important;
}
@keyframes jetBlastAway {
    0%   { transform: scale(1); opacity: 1; filter: brightness(1); }
    14%  { transform: scale(1.04); opacity: 1; filter: brightness(2.6) saturate(1.4); }
    100% { transform: scale(1.55) rotate(2.5deg); opacity: 0; filter: blur(16px) brightness(1.8); }
}
@keyframes jetBlastReturn {
    from { opacity: 0; transform: scale(0.9) translateY(18px); filter: blur(6px); }
    to   { opacity: 1; transform: none; filter: none; }
}

body.jet-fx-shake .apple-header,
body.jet-fx-shake .st-key-nav_mode,
body.jet-fx-shake .st-key-tab_wrapper,
body.jet-fx-shake .jet-send-footer {
    animation: jetShake 0.62s cubic-bezier(0.36, 0.07, 0.19, 0.97) both;
}
@keyframes jetShake {
    10%, 90% { transform: translate3d(-2px, 1px, 0); }
    20%, 80% { transform: translate3d(5px, -3px, 0); }
    30%, 50%, 70% { transform: translate3d(-9px, 4px, 0); }
    40%, 60% { transform: translate3d(9px, -4px, 0); }
    100% { transform: none; }
}

/* ==========================================
   멀티 파일 목록
   ========================================== */
.multi-file-head {
    display: flex;
    justify-content: space-between;
    align-items: center;
    margin-top: 1rem;
    color: #e2e8f0;
    font-weight: 600;
    font-size: 0.98rem;
}

.file-list {
    display: flex;
    flex-direction: column;
    gap: 6px;
    margin-top: 0.8rem;
}

.file-row {
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 0.55rem 0.8rem;
    background: rgba(255, 255, 255, 0.04);
    border: 1px solid rgba(255, 255, 255, 0.07);
    border-radius: 12px;
    font-size: 0.9rem;
}

.file-row-icon {
    font-size: 1.15rem;
    width: 26px;
    text-align: center;
}

.file-row-name {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    color: #f1f5f9;
    font-weight: 500;
}

.file-row-size {
    color: #94a3b8;
    font-size: 0.8rem;
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
}

.file-row-more {
    justify-content: center;
    color: #94a3b8;
    font-size: 0.82rem;
}

.st-key-each_files .stDownloadButton > button {
    font-size: 0.92rem !important;
    padding: 0.6rem 1rem !important;
    font-weight: 600 !important;
    background: rgba(255, 255, 255, 0.06) !important;
    border: 1px solid rgba(255, 255, 255, 0.14) !important;
    box-shadow: none !important;
}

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

/* 전송 취소 및 즉시 파기 버튼 — 위험 빨간색 */
.st-key-btn_cancel_destroy button {
    background: linear-gradient(135deg, #dc2626 0%, #b91c1c 55%, #991b1b 100%) !important;
    border: 1px solid rgba(252, 165, 165, 0.55) !important;
    box-shadow: 0 10px 28px -5px rgba(220, 38, 38, 0.55) !important;
    color: #ffffff !important;
}
.st-key-btn_cancel_destroy button:hover {
    transform: translateY(-2px) !important;
    box-shadow: 0 16px 36px -5px rgba(220, 38, 38, 0.75) !important;
    border-color: rgba(254, 202, 202, 0.7) !important;
    background: linear-gradient(135deg, #ef4444 0%, #dc2626 55%, #b91c1c 100%) !important;
}

/* ==========================================
   드롭존: 기본 "Drop here" / 호버 2초 후 문 열림 + 빠른 흡입
   ========================================== */
[data-testid="stFileUploader"] {
    background: rgba(15, 23, 42, 0.7) !important;
    backdrop-filter: blur(28px) saturate(180%) !important;
    -webkit-backdrop-filter: blur(28px) saturate(180%) !important;
    border: 1px solid rgba(255, 255, 255, 0.12) !important;
    border-radius: 24px !important;
    padding: 0.45rem !important;
    transition: border-color 0.3s ease, box-shadow 0.3s ease, background 0.3s ease !important;
    box-shadow: 0 20px 50px rgba(0, 0, 0, 0.4), inset 0 1px 0 rgba(255, 255, 255, 0.12) !important;
    position: relative;
    overflow: hidden;
}
[data-testid="stFileUploader"]::before {
    content: "";
    position: absolute;
    top: 0; left: 0; right: 0;
    height: 1px;
    background: linear-gradient(90deg, transparent, rgba(255, 255, 255, 0.28), transparent);
    pointer-events: none;
    z-index: 6;
}
[data-testid="stFileUploader"]:hover {
    border-color: rgba(56, 189, 248, 0.4) !important;
    background: rgba(12, 18, 34, 0.85) !important;
    box-shadow: 0 20px 50px rgba(0, 0, 0, 0.45), 0 0 0 1px rgba(56, 189, 248, 0.12), inset 0 1px 0 rgba(255, 255, 255, 0.12) !important;
}
[data-testid="stFileUploader"] section {
    border: 1.5px dashed rgba(148, 163, 184, 0.32) !important;
    border-radius: 18px !important;
    background: rgba(255, 255, 255, 0.03) !important;
    min-height: 200px !important;
    display: flex !important;
    flex-direction: column !important;
    align-items: center !important;
    justify-content: center !important;
    cursor: pointer !important;
    position: relative !important;
    overflow: hidden !important;
    perspective: 1000px !important;
    transform-style: preserve-3d !important;
    transition: border-color 0.3s ease, background 0.3s ease, transform 0.25s ease !important;
}
[data-testid="stFileUploader"] section [data-testid="stMarkdownContainer"],
[data-testid="stFileUploader"] section small,
[data-testid="stFileUploader"] section > div > span,
[data-testid="stFileUploader"] section p {
    opacity: 0 !important;
    height: 0 !important;
    overflow: hidden !important;
    margin: 0 !important;
    padding: 0 !important;
    font-size: 0 !important;
    pointer-events: none !important;
}
[data-testid="stFileUploader"] section::after {
    content: "Drop here";
    position: absolute;
    left: 50%;
    top: 50%;
    transform: translate(-50%, -50%);
    font-size: 1.35rem;
    font-weight: 600;
    letter-spacing: 0.04em;
    color: #94a3b8;
    text-shadow: 0 0 18px rgba(148, 163, 184, 0.2);
    z-index: 5;
    pointer-events: none;
    white-space: nowrap;
    transition: color 0.2s ease, transform 0.35s cubic-bezier(0.22, 1, 0.36, 1), opacity 0.25s ease, text-shadow 0.25s ease;
}
[data-testid="stFileUploader"] section::before {
    content: "";
    position: absolute;
    top: 0; left: 0;
    width: 50.6%;
    height: 100%;
    background: linear-gradient(90deg, rgba(15, 23, 42, 0.98) 0%, rgba(22, 30, 52, 0.97) 75%, rgba(15, 23, 42, 0.75) 100%);
    border-right: 1px solid rgba(148, 163, 184, 0.2);
    box-shadow: inset -10px 0 28px rgba(0, 0, 0, 0.4);
    transform-origin: left center;
    transform: translateX(0) rotateY(0deg);
    transition: transform 0.16s cubic-bezier(0.15, 0.9, 0.2, 1), opacity 0.12s ease;
    z-index: 3;
    pointer-events: none;
    border-radius: 18px 0 0 18px;
}
.jet-drop-door-r {
    position: absolute;
    top: 0; right: 0;
    width: 50.6%;
    height: 100%;
    background: linear-gradient(270deg, rgba(15, 23, 42, 0.98) 0%, rgba(22, 30, 52, 0.97) 75%, rgba(15, 23, 42, 0.75) 100%);
    border-left: 1px solid rgba(148, 163, 184, 0.2);
    box-shadow: inset 10px 0 28px rgba(0, 0, 0, 0.4);
    transform-origin: right center;
    transform: translateX(0) rotateY(0deg);
    transition: transform 0.16s cubic-bezier(0.15, 0.9, 0.2, 1), opacity 0.12s ease;
    z-index: 3;
    pointer-events: none;
    border-radius: 0 18px 18px 0;
}
.jet-drop-vortex {
    position: absolute;
    inset: 0;
    z-index: 2;
    pointer-events: none;
    opacity: 0;
    transition: opacity 0.25s ease;
    background:
        radial-gradient(circle at 50% 50%, #000 0%, #000 7%, transparent 8.5%),
        radial-gradient(ellipse 70% 55% at 50% 50%, transparent 18%, rgba(56, 189, 248, 0.1) 32%, transparent 52%),
        conic-gradient(from 0deg at 50% 50%,
            rgba(56, 189, 248, 0),
            rgba(99, 102, 241, 0.18),
            rgba(168, 85, 247, 0.14),
            rgba(56, 189, 248, 0),
            rgba(14, 165, 233, 0.2),
            rgba(99, 102, 241, 0.12),
            rgba(56, 189, 248, 0));
}
.jet-drop-particle {
    position: absolute;
    left: var(--x, 50%);
    top: var(--y, 50%);
    width: 3px;
    height: 3px;
    border-radius: 50%;
    background: #e0f2fe;
    box-shadow: 0 0 6px 2px rgba(56, 189, 248, 0.85);
    opacity: 0;
    transform: translate(-50%, -50%) scale(1);
}
[data-testid="stFileUploader"].jet-drop-suck {
    border-color: rgba(251, 146, 60, 0.5) !important;
    background: #000 !important;
    box-shadow:
        0 28px 70px rgba(0, 0, 0, 0.85),
        0 0 0 1px rgba(251, 146, 60, 0.3),
        0 0 70px rgba(99, 102, 241, 0.3),
        inset 0 0 90px rgba(0, 0, 0, 1) !important;
}
[data-testid="stFileUploader"].jet-drop-suck section {
    border-color: transparent !important;
    /* 터널 블랙홀 — 중심이 깊이 빨려 들어가는 배경 */
    background:
        radial-gradient(circle at 50% 50%,
            #000 0%,
            #000 5%,
            #04020a 9%,
            #0c0618 14%,
            #160c2c 20%,
            #1e1040 28%,
            #1a1848 38%,
            #121e3a 50%,
            #0a1428 64%,
            #050a16 78%,
            #020308 100%),
        radial-gradient(circle at 50% 50%,
            transparent 0%,
            transparent 7%,
            rgba(255, 170, 80, 0.45) 8.2%,
            rgba(255, 100, 30, 0.22) 10%,
            transparent 14%) !important;
    box-shadow:
        inset 0 0 140px rgba(0, 0, 0, 1),
        inset 0 0 50px rgba(99, 102, 241, 0.25),
        inset 0 0 10px rgba(255, 150, 60, 0.4);
    transform: scale(0.92) perspective(650px) rotateX(10deg);
    animation: jetDropPulse 0.55s ease-in-out infinite alternate;
    transition: transform 0.18s cubic-bezier(0.15, 0.9, 0.2, 1), background 0.18s ease !important;
}
@keyframes jetDropPulse {
    from { transform: scale(0.92) perspective(650px) rotateX(10deg); filter: brightness(1); }
    to   { transform: scale(0.87) perspective(650px) rotateX(14deg); filter: brightness(1.18); }
}
/* 문 — 빠르게 크게 열림 */
[data-testid="stFileUploader"].jet-drop-suck section::before {
    transform: translateX(-92%) rotateY(-88deg) scaleX(0.45);
    opacity: 0.15;
    box-shadow: inset -60px 0 80px rgba(0, 0, 0, 0.95), 14px 0 40px rgba(251, 146, 60, 0.3);
}
[data-testid="stFileUploader"].jet-drop-suck .jet-drop-door-r {
    transform: translateX(92%) rotateY(88deg) scaleX(0.45);
    opacity: 0.15;
    box-shadow: inset 60px 0 80px rgba(0, 0, 0, 0.95), -14px 0 40px rgba(251, 146, 60, 0.3);
}
[data-testid="stFileUploader"].jet-drop-suck section::after {
    color: rgba(255, 210, 160, 0.55);
    text-shadow: 0 0 28px rgba(251, 146, 60, 0.9), 0 0 50px rgba(99, 102, 241, 0.6);
    transform: translate(-50%, -50%) scale(0.22);
    letter-spacing: 0.35em;
    opacity: 0.35;
}
[data-testid="stFileUploader"].jet-drop-suck .jet-drop-vortex {
    opacity: 1;
    animation: jetVortexSpin 2.4s linear infinite;
    background:
        radial-gradient(circle at 50% 50%, #000 0%, #000 5%, transparent 5.8%),
        radial-gradient(circle at 50% 50%,
            transparent 5.5%,
            rgba(255, 190, 100, 0.6) 6.5%,
            rgba(255, 120, 40, 0.28) 8.5%,
            transparent 12%),
        repeating-radial-gradient(circle at 50% 50%,
            transparent 0,
            transparent 9px,
            rgba(99, 102, 241, 0.09) 10px,
            transparent 12px),
        conic-gradient(from 0deg at 50% 50%,
            rgba(56, 189, 248, 0),
            rgba(99, 102, 241, 0.32),
            rgba(168, 85, 247, 0.25),
            rgba(251, 146, 60, 0.2),
            rgba(56, 189, 248, 0),
            rgba(14, 165, 233, 0.28),
            rgba(99, 102, 241, 0.22),
            rgba(56, 189, 248, 0));
}
@keyframes jetVortexSpin {
    from { filter: brightness(1.05); transform: scale(1) rotate(0deg); }
    to   { filter: brightness(1.3); transform: scale(1.18) rotate(360deg); }
}
[data-testid="stFileUploader"].jet-drop-suck .jet-drop-particle {
    animation: jetParticleSuck 0.55s cubic-bezier(0.5, 0, 0.92, 0.15) infinite;
    animation-delay: var(--delay, 0s);
    width: 2px;
    height: 16px;
    border-radius: 2px;
    background: linear-gradient(to bottom, #fff, rgba(251, 146, 60, 0.85), transparent);
    box-shadow: 0 0 10px 2px rgba(255, 170, 80, 0.75);
}
@keyframes jetParticleSuck {
    0%   { opacity: 0; transform: translate(-50%, -50%) scaleY(1.8); left: var(--x); top: var(--y); }
    8%   { opacity: 1; }
    100% { opacity: 0; transform: translate(-50%, -50%) scaleY(0.1) scaleX(0.25); left: 50%; top: 50%; }
}
[data-testid="stFileUploader"] button,
[data-testid="stFileUploader"] [data-testid="stBaseButton-secondary"],
[data-testid="stFileUploader"] [data-testid="baseButton-secondary"],
[data-testid="stFileUploader"] button[kind="secondary"] {
    display: none !important;
    visibility: hidden !important;
    width: 0 !important;
    height: 0 !important;
    padding: 0 !important;
    margin: 0 !important;
    opacity: 0 !important;
    pointer-events: none !important;
}
[data-testid="stFileUploader"] [data-testid="stMarkdownContainer"] p,
[data-testid="stFileUploader"] small,
[data-testid="stFileUploader"] span {
    color: #94a3b8 !important;
    font-size: 0.9rem !important;
}

#MainMenu {visibility: hidden;}
footer {visibility: hidden;}

/* Desktop-matched mobile layout — PC와 동일한 색상/가독성 강제 */
@media (max-width: 640px) {
    .main .block-container { max-width: 740px !important; padding: 1rem 1rem 2.5rem !important; }
    .apple-header { padding: 1rem .25rem; margin-bottom: 1rem; }
    .brand-title { font-size: clamp(2rem, 8vw, 2.8rem) !important; letter-spacing: -.035em !important; color: #ffffff !important; }
    .brand-subtitle { font-size: .95rem !important; line-height: 1.55 !important; color: #94a3b8 !important; }
    .glass-card { padding: 1.25rem !important; border-radius: 21px !important; }
    .st-key-nav_mode div[data-baseweb="button-group"] { width: 240px !important; }
    .st-key-nav_mode div[data-baseweb="button-group"] > button { min-height: 40px !important; padding: .5rem .7rem !important; font-size: .9rem !important; }
    .st-key-nav_mode div[data-baseweb="button-group"] > button p { font-size: .9rem !important; }

    /* 모바일에서도 텍스트 색상 PC와 동일하게 강제 */
    html, body, [class*="css"], .stApp, p, span, label, div, h1, h2, h3, h4, h5, h6 {
        color: #f8fafc !important;
    }
    .brand-subtitle, .pill-badge, small, [data-testid="stMarkdownContainer"] p {
        color: #94a3b8 !important;
    }
    div[data-testid="stTextInput"] input {
        color: #ffffff !important;
        -webkit-text-fill-color: #ffffff !important;
    }
    div[data-testid="stTextInput"] input[aria-label="4자리 전송 코드 입력"] {
        color: #ffffff !important;
        -webkit-text-fill-color: #ffffff !important;
        font-size: 2rem !important;
        letter-spacing: 12px !important;
    }
    [data-testid="stFileUploader"] [data-testid="stMarkdownContainer"] p,
    [data-testid="stFileUploader"] small,
    [data-testid="stFileUploader"] span {
        color: #94a3b8 !important;
    }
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
mode_options = ["Send", "Receive"]

# Migrate older session labels to the new short switch labels.
_mode_migration = {
    "파일 보내기 (Send)": "Send",
    "파일 받기 (Receive)": "Receive",
    "Send": "Send",
    "Receive": "Receive",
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
    st.session_state.current_mode = "Receive" if url_code else "Send"

if url_code and st.session_state.get("_applied_url_code") != url_code:
    st.session_state._applied_url_code = url_code
    st.session_state.current_mode = "Receive"
    st.session_state.nav_mode = "Receive"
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
<p class="brand-subtitle">로그인없이 빠르게 파일을 전송할 수 있습니다.<br>보안 걱정없이 전송 후, <b>빠르게 파일을 파기할 수 있습니다.</p>
</div>""", unsafe_allow_html=True)

# ==========================================
# Mode Selection — 단일 버튼 (내부 segmented는 블랙홀 FX용으로 유지, 화면에는 숨김)
# ==========================================
def handle_mode_change():
    picked = st.session_state.get("nav_mode")
    if picked in mode_options:
        st.session_state.current_mode = picked
    else:
        st.session_state.nav_mode = st.session_state.current_mode

# 블랙홀 전환 엔진이 쓰는 segmented (CSS로 숨김)
st.segmented_control(
    "전송 모드 선택",
    mode_options,
    selection_mode="single",
    key="nav_mode",
    on_change=handle_mode_change,
    label_visibility="collapsed",
)

# 화면에 보이는 단일 토글 버튼: 반대 모드 이름 표시
_next_label = "Receive" if st.session_state.current_mode == "Send" else "Send"
st.markdown('<div class="jet-mode-one-btn">', unsafe_allow_html=True)
st.button(_next_label, key="btn_mode_one", use_container_width=False)
st.markdown("</div>", unsafe_allow_html=True)

JET_FX_ENGINE = r"""function(window){
"use strict";
var VER = "v9";
if (window.__jetFxVer === VER) { return; }
window.__jetFxVer = VER;
try { if (window.__jetSendGlobalObserver) { window.__jetSendGlobalObserver.disconnect(); } } catch (e) {}

var document = window.document;
var raf = function (f) { return window.requestAnimationFrame(f); };
var now = function () { return window.performance.now(); };
var setTimeout = window.setTimeout.bind(window);
var clearTimeout = window.clearTimeout.bind(window);
var MutationObserver = window.MutationObserver;
var KeyboardEvent = window.KeyboardEvent;
var TAU = Math.PI * 2;

var reduced = false;
try { reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches; } catch (e) {}

/* ---------- utils ---------- */
function clamp(v, a, b) { return Math.max(a, Math.min(b, v)); }
function lerp(a, b, t) { return a + (b - a) * t; }
function smooth(a, b, v) { var t = clamp((v - a) / (b - a), 0, 1); return t * t * (3 - 2 * t); }
function rand(a, b) { return a + Math.random() * (b - a); }
function gauss() {
  var u = 0, v = 0;
  while (u === 0) u = Math.random();
  while (v === 0) v = Math.random();
  return Math.sqrt(-2 * Math.log(u)) * Math.cos(TAU * v);
}

/* ==========================================================
   1. BLACK HOLE (canvas)
   ========================================================== */
var overlay = null, bhCanvas = null, bhCtx = null;
var BH = {
  active: false, open: 0, target: 0, t: 0, last: 0, flash: 0,
  zph: 0, rot: 0, ring: 0,
  w: 0, h: 0, dpr: 1, cx: 0, cy: 0, R: 200, Rmax: 600,
  parts: [], tex: null
};
var PALETTE = [
  [255, 255, 255], [186, 214, 255], [147, 197, 253], [196, 181, 253],
  [103, 232, 249], [249, 168, 212], [253, 224, 171]
];

function ensureOverlay() {
  overlay = document.getElementById("jet-blackhole-vortex");
  if (overlay && overlay.dataset.fxVer !== VER) { overlay.remove(); overlay = null; }
  if (!overlay) {
    overlay = document.createElement("div");
    overlay.id = "jet-blackhole-vortex";
    overlay.dataset.fxVer = VER;
    bhCanvas = document.createElement("canvas");
    overlay.appendChild(bhCanvas);
    document.body.appendChild(overlay);
    bhCtx = bhCanvas.getContext("2d");
  } else if (!bhCanvas || !overlay.contains(bhCanvas)) {
    bhCanvas = overlay.querySelector("canvas");
    bhCtx = bhCanvas.getContext("2d");
  }
}

function bhResize() {
  var dpr = Math.min(window.devicePixelRatio || 1, 1.5);
  var w = window.innerWidth, h = window.innerHeight;
  bhCanvas.width = Math.round(w * dpr);
  bhCanvas.height = Math.round(h * dpr);
  BH.w = w; BH.h = h; BH.dpr = dpr;
  BH.cx = w / 2; BH.cy = h / 2;
  var vmin = Math.min(w, h);
  BH.R = Math.min(0.26 * vmin, 240);          /* 기존 블랙홀 크기 유지 */
  BH.Rmax = Math.hypot(w, h) / 2 * 1.04;
  bhCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
}

function armColor(t) {
  if (Math.random() < 0.1) return [249, 168, 212];
  if (t < 0.3) {
    var u = t / 0.3;
    return [lerp(255, 190, u) | 0, lerp(228, 210, u) | 0, lerp(190, 255, u) | 0];
  }
  var v = (t - 0.3) / 0.7;
  return [lerp(190, 176, v) | 0, lerp(210, 140, v) | 0, 255];
}

/* 나선 은하 텍스처 (한 번만 생성) */
function buildGalaxyTexture() {
  var S = 1000;
  var c = document.createElement("canvas");
  c.width = S; c.height = S;
  var x = c.getContext("2d");
  x.translate(S / 2, S / 2);
  x.globalCompositeOperation = "lighter";
  var half = S / 2 * 0.97, ARMS = 4, i, arm, t, rr, th, col;

  var g = x.createRadialGradient(0, 0, 0, 0, 0, half * 0.34);
  g.addColorStop(0, "rgba(255,240,215,0.6)");
  g.addColorStop(0.4, "rgba(255,190,130,0.24)");
  g.addColorStop(1, "rgba(255,170,120,0)");
  x.fillStyle = g;
  x.beginPath(); x.arc(0, 0, half * 0.34, 0, TAU); x.fill();

  for (arm = 0; arm < ARMS; arm++) {
    for (i = 0; i < 70; i++) {
      t = i / 70;
      rr = half * (0.12 + 0.85 * t);
      th = arm * TAU / ARMS - 3.1 * Math.log(1 + 4 * t);
      var bx = Math.cos(th) * rr + gauss() * half * 0.025;
      var by = Math.sin(th) * rr + gauss() * half * 0.025;
      var br = half * (0.05 + 0.07 * t);
      col = armColor(t);
      var gr = x.createRadialGradient(bx, by, 0, bx, by, br);
      gr.addColorStop(0, "rgba(" + col[0] + "," + col[1] + "," + col[2] + ",0.10)");
      gr.addColorStop(1, "rgba(" + col[0] + "," + col[1] + "," + col[2] + ",0)");
      x.fillStyle = gr;
      x.beginPath(); x.arc(bx, by, br, 0, TAU); x.fill();
    }
  }

  for (i = 0; i < 6500; i++) {
    arm = (Math.random() * ARMS) | 0;
    t = Math.pow(Math.random(), 0.85);
    rr = half * (0.08 + 0.9 * t);
    th = arm * TAU / ARMS - 3.1 * Math.log(1 + 4 * t);
    var sc = half * (0.012 + 0.07 * t);
    var px = Math.cos(th) * rr + gauss() * sc;
    var py = Math.sin(th) * rr + gauss() * sc;
    col = armColor(t);
    x.fillStyle = "rgba(" + col[0] + "," + col[1] + "," + col[2] + "," + (0.25 + Math.random() * 0.6).toFixed(2) + ")";
    var s = 0.8 + Math.random() * 1.4;
    x.fillRect(px, py, s, s);
  }
  for (i = 0; i < 220; i++) {
    arm = (Math.random() * ARMS) | 0;
    t = Math.random();
    rr = half * (0.1 + 0.85 * t);
    th = arm * TAU / ARMS - 3.1 * Math.log(1 + 4 * t);
    x.fillStyle = "rgba(255,255,255," + (0.6 + Math.random() * 0.4).toFixed(2) + ")";
    var s2 = 1.6 + Math.random() * 1.8;
    x.fillRect(Math.cos(th) * rr + gauss() * half * 0.03, Math.sin(th) * rr + gauss() * half * 0.03, s2, s2);
  }

  x.globalCompositeOperation = "destination-in";
  var m = x.createRadialGradient(0, 0, 0, 0, 0, half);
  m.addColorStop(0, "rgba(0,0,0,1)");
  m.addColorStop(0.62, "rgba(0,0,0,1)");
  m.addColorStop(0.98, "rgba(0,0,0,0)");
  x.fillStyle = m;
  x.fillRect(-S / 2, -S / 2, S, S);
  return c;
}

function placePart(p, initial) {
  var R = BH.R;
  p.age = initial ? 1 : 0;
  if (p.g) {
    var k = initial ? rand(1.08, 3.7) : rand(2.5, 3.9);
    p.r = k * R;
    var arm = (Math.random() * 4) | 0;
    p.a = arm * Math.PI / 2 - 2.3 * Math.log(k) + gauss() * 0.2;
    p.s = rand(0.7, 1.9);
    p.c = PALETTE[(Math.random() * PALETTE.length) | 0];
    p.al = rand(0.5, 1);
  } else {
    if (initial) {
      var x, y, r, tries = 0;
      do {
        x = Math.random() * BH.w - BH.cx;
        y = Math.random() * BH.h - BH.cy;
        r = Math.hypot(x, y);
        tries++;
      } while (r < R * 1.15 && tries < 12);
      p.r = Math.max(r, R * 1.15);
      p.a = Math.atan2(y, x);
    } else {
      p.r = rand(0.78, 1.0) * BH.Rmax;
      p.a = rand(0, TAU);
    }
    p.s = rand(0.5, 2.0);
    p.c = PALETTE[(Math.random() * 4) | 0];
    p.al = rand(0.35, 0.95);
  }
}

function initParts() {
  BH.parts.length = 0;
  var N = clamp(Math.round(BH.w * BH.h / 1250), 700, 1700);
  for (var i = 0; i < N; i++) {
    var p = { g: (i % 2 === 0), r: 0, a: 0, s: 1, c: PALETTE[0], al: 1, age: 1, tw: Math.random() * TAU };
    placePart(p, true);
    BH.parts.push(p);
  }
}

function bhStop() {
  BH.active = false;
  if (bhCtx) bhCtx.clearRect(0, 0, BH.w, BH.h);
  if (overlay) overlay.classList.remove("active");
}

function bhFrame(ts) {
  if (!BH.active) return;
  var dt = clamp((ts - BH.last) / 1000, 0.001, 0.034);
  BH.last = ts;
  BH.t += dt;

  var rate = BH.target > BH.open ? 7 : 6.5;
  BH.open += (BH.target - BH.open) * Math.min(1, dt * rate);
  if (BH.target === 0 && BH.open < 0.012) { bhStop(); return; }

  var o = BH.open, ctx = bhCtx, cx = BH.cx, cy = BH.cy, R = BH.R, w = BH.w, h = BH.h;
  var speed = clamp(BH.t / 1.1, 0, 1);
  var gain = (0.55 + 1.0 * speed) * Math.min(1, o * 1.5);
  var Reff = R * Math.pow(o, 0.75);
  BH.zph += dt / (3.0 - 1.2 * speed);
  BH.rot += dt * (0.45 + 0.75 * speed);
  BH.ring += dt * 1.6;
  BH.flash = Math.max(0, BH.flash - dt * 1.8);

  ctx.setTransform(BH.dpr, 0, 0, BH.dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);
  ctx.globalCompositeOperation = "source-over";
  ctx.globalAlpha = 1;

  /* (1) 어두운 심연: 중심일수록 어둡게, 가장자리는 배경이 보이게 */
  var ab = ctx.createRadialGradient(cx, cy, 0, cx, cy, BH.Rmax);
  ab.addColorStop(0, "rgba(0,0,0," + (0.97 * o).toFixed(3) + ")");
  ab.addColorStop(0.30, "rgba(1,3,12," + (0.88 * o).toFixed(3) + ")");
  ab.addColorStop(0.62, "rgba(2,4,15," + (0.55 * o).toFixed(3) + ")");
  ab.addColorStop(1, "rgba(2,4,15," + (0.22 * o).toFixed(3) + ")");
  ctx.fillStyle = ab;
  ctx.fillRect(0, 0, w, h);

  /* (2) 은하수 소용돌이: 두 겹이 번갈아 안쪽으로 줌인되며 회전 */
  ctx.globalCompositeOperation = "lighter";
  if (!BH.tex) BH.tex = buildGalaxyTexture();
  var li, ph, sc, al, size;
  for (li = 0; li < 2; li++) {
    ph = (BH.zph + li * 0.5) % 1;
    sc = lerp(1.35, 0.42, ph * 0.65 + ph * ph * 0.35);
    al = Math.pow(Math.sin(Math.PI * ph), 1.1);
    size = 2 * 3.2 * R * sc * (0.4 + 0.6 * o);
    ctx.save();
    ctx.translate(cx, cy);
    ctx.rotate(BH.rot + ph * 2.2 + li * 0.9);
    ctx.globalAlpha = clamp(al * 0.85 * o, 0, 1);
    ctx.drawImage(BH.tex, -size / 2, -size / 2, size, size);
    ctx.restore();
  }
  ctx.globalAlpha = 1;

  /* (3) 빨려드는 별/먼지 입자 (배경 별 + 은하 입자) */
  ctx.lineCap = "round";
  var tau = 0.038 + 0.03 * speed;
  var parts = BH.parts, i, p, k, vr, wv, rb, an, x0, y0, x1, y1, near, edge, tw, a2, cr, cg, cb;
  for (i = 0; i < parts.length; i++) {
    p = parts[i];
    k = Math.max(p.r / R, 0.25);
    /* 가운데로 더 강하게 빨려 들어가는 갤럭시 흡입감 */
    vr = (0.55 + 3.9 / Math.pow(k, 1.72)) * R * gain;
    wv = (0.55 + 4.2 / Math.pow(k, 1.55)) * gain;
    p.r -= vr * dt;
    p.a += wv * dt;
    p.age += dt;
    if (p.r < Reff * 1.03) { placePart(p, false); continue; }
    rb = p.r + vr * tau * 1.35;
    an = p.a - wv * tau * 1.15;
    x1 = cx + Math.cos(p.a) * p.r; y1 = cy + Math.sin(p.a) * p.r;
    x0 = cx + Math.cos(an) * rb;   y0 = cy + Math.sin(an) * rb;
    near = 1 - smooth(1.0, 2.8, p.r / R);
    edge = smooth(1.02, 1.3, p.r / Math.max(Reff, 1));
    tw = 0.78 + 0.22 * Math.sin(BH.t * 6 + p.tw);
    a2 = p.al * edge * tw * smooth(0, 0.35, p.age) * Math.min(1, o * 2);
    if (a2 < 0.02) continue;
    cr = (p.c[0] + (255 - p.c[0]) * near * 0.9) | 0;
    cg = (p.c[1] + (200 - p.c[1]) * near) | 0;
    cb = (p.c[2] + (120 - p.c[2]) * near) | 0;
    ctx.strokeStyle = "rgba(" + cr + "," + cg + "," + cb + "," + a2.toFixed(2) + ")";
    ctx.lineWidth = p.s * (1 + near * 0.9);
    ctx.beginPath(); ctx.moveTo(x0, y0); ctx.lineTo(x1, y1); ctx.stroke();
  }

  /* (4) 사건의 지평선 주변 뜨거운 강착 빛 */
  var gg = ctx.createRadialGradient(cx, cy, Reff * 0.96, cx, cy, Reff * 1.9);
  gg.addColorStop(0, "rgba(255,238,205," + (0.85 * o).toFixed(3) + ")");
  gg.addColorStop(0.10, "rgba(255,176,96," + (0.5 * o).toFixed(3) + ")");
  gg.addColorStop(0.35, "rgba(236,120,200," + (0.2 * o).toFixed(3) + ")");
  gg.addColorStop(0.70, "rgba(96,120,255," + (0.08 * o).toFixed(3) + ")");
  gg.addColorStop(1, "rgba(40,60,160,0)");
  ctx.fillStyle = gg;
  ctx.beginPath(); ctx.arc(cx, cy, Reff * 1.9, 0, TAU); ctx.fill();

  /* (5) 도플러 광자 고리 */
  ctx.globalCompositeOperation = "source-over";
  if (ctx.createConicGradient) {
    var cgd = ctx.createConicGradient(BH.ring, cx, cy);
    cgd.addColorStop(0, "rgba(255,250,235," + (0.95 * o).toFixed(3) + ")");
    cgd.addColorStop(0.18, "rgba(255,190,120," + (0.55 * o).toFixed(3) + ")");
    cgd.addColorStop(0.5, "rgba(140,160,255," + (0.22 * o).toFixed(3) + ")");
    cgd.addColorStop(0.82, "rgba(255,190,120," + (0.55 * o).toFixed(3) + ")");
    cgd.addColorStop(1, "rgba(255,250,235," + (0.95 * o).toFixed(3) + ")");
    ctx.strokeStyle = cgd;
  } else {
    ctx.strokeStyle = "rgba(255,235,210," + (0.7 * o).toFixed(3) + ")";
  }
  ctx.lineWidth = Math.max(1.5, Reff * 0.035);
  ctx.shadowColor = "rgba(255,200,140,0.9)";
  ctx.shadowBlur = Reff * 0.12;
  ctx.beginPath(); ctx.arc(cx, cy, Reff * 1.012, 0, TAU); ctx.stroke();
  ctx.shadowBlur = 0;

  /* (6) 사건의 지평선 (완전한 검정) */
  ctx.fillStyle = "#000";
  ctx.beginPath(); ctx.arc(cx, cy, Reff, 0, TAU); ctx.fill();

  /* (7) 닫힐 때 섬광 */
  if (BH.flash > 0.01) {
    ctx.globalCompositeOperation = "lighter";
    var fr = BH.Rmax * 0.55;
    var fg = ctx.createRadialGradient(cx, cy, 0, cx, cy, fr);
    fg.addColorStop(0, "rgba(255,255,255," + (0.55 * BH.flash).toFixed(3) + ")");
    fg.addColorStop(0.4, "rgba(160,190,255," + (0.22 * BH.flash).toFixed(3) + ")");
    fg.addColorStop(1, "rgba(80,100,255,0)");
    ctx.fillStyle = fg;
    ctx.fillRect(0, 0, w, h);
  }
  ctx.globalCompositeOperation = "source-over";

  raf(bhFrame);
}

function startBH() {
  ensureOverlay();
  bhResize();
  if (!BH.active) {
    initParts();
    BH.t = 0; BH.zph = 0; BH.rot = 0; BH.open = 0.001; BH.flash = 0;
    BH.last = now();
    BH.active = true;
    overlay.classList.add("active");
    raf(bhFrame);
  } else {
    overlay.classList.add("active");
  }
  BH.target = 1;
}

function endBH() {
  BH.target = 0;
  BH.flash = 1;
}

/* ==========================================================
   2. EXPLOSION (canvas) - 전송 취소 / 1회 파기
   ========================================================== */
var BM = { active: false, t: 0, last: 0, w: 0, h: 0, dpr: 1, ox: 0, oy: 0, maxR: 0, parts: [], rings: [], puffs: [], canvas: null, ctx: null };

function ensureBoom() {
  var c = document.getElementById("jet-fx-boom");
  if (!c) {
    c = document.createElement("canvas");
    c.id = "jet-fx-boom";
    document.body.appendChild(c);
  }
  BM.canvas = c;
  BM.ctx = c.getContext("2d");
}

function boomResize() {
  var dpr = Math.min(window.devicePixelRatio || 1, 1.5);
  var w = window.innerWidth, h = window.innerHeight;
  BM.canvas.width = Math.round(w * dpr);
  BM.canvas.height = Math.round(h * dpr);
  BM.dpr = dpr; BM.w = w; BM.h = h;
  BM.maxR = Math.hypot(w, h);
  BM.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
}

function explode(ox, oy) {
  if (reduced) return;
  ensureBoom();
  boomResize();
  BM.ox = (typeof ox === "number") ? ox : BM.w / 2;
  BM.oy = (typeof oy === "number") ? oy : BM.h * 0.48;
  BM.t = 0; BM.last = now();
  BM.parts = []; BM.rings = []; BM.puffs = [];
  var i, a, sp;
  var n = clamp(Math.round(BM.w * BM.h / 5200), 140, 340);
  for (i = 0; i < n; i++) {
    a = rand(0, TAU);
    sp = rand(240, 1500) * (Math.random() < 0.18 ? 1.7 : 1);
    BM.parts.push({ k: 0, x: BM.ox, y: BM.oy, vx: Math.cos(a) * sp, vy: Math.sin(a) * sp - rand(0, 140), life: rand(0.7, 1.7), age: 0, s: rand(1, 3.2), h: rand(8, 50) });
  }
  for (i = 0; i < 40; i++) {
    a = rand(0, TAU);
    sp = rand(260, 950);
    BM.parts.push({ k: 1, x: BM.ox, y: BM.oy, vx: Math.cos(a) * sp, vy: Math.sin(a) * sp - rand(0, 100), life: rand(1.0, 1.9), age: 0, rot: rand(0, TAU), vr: rand(-9, 9), sw: rand(4, 13), sh: rand(2, 6) });
  }
  BM.rings = [
    { d: 0,    w: 16, c: "255,236,200" },
    { d: 0.07, w: 10, c: "255,170,90" },
    { d: 0.15, w: 7,  c: "190,225,255" }
  ];
  var small = BM.w < 600 ? 0.6 : 1;
  for (i = 0; i < 14; i++) {
    a = rand(0, TAU);
    var dist = rand(0, 60);
    BM.puffs.push({ x: BM.ox + Math.cos(a) * dist, y: BM.oy + Math.sin(a) * dist, vx: Math.cos(a) * rand(30, 120), vy: Math.sin(a) * rand(30, 120) - 20, r0: rand(30, 70) * small, r1: rand(160, 330) * small, life: rand(0.9, 1.5), age: 0 });
  }
  document.body.classList.remove("jet-fx-shake");
  void document.body.offsetWidth;
  document.body.classList.add("jet-fx-shake");
  setTimeout(function () { document.body.classList.remove("jet-fx-shake"); }, 700);
  if (!BM.active) { BM.active = true; raf(boomFrame); }
}

function boomFrame(ts) {
  if (!BM.active) return;
  var dt = clamp((ts - BM.last) / 1000, 0.001, 0.034);
  BM.last = ts;
  BM.t += dt;
  var t = BM.t, ctx = BM.ctx, w = BM.w, h = BM.h, ox = BM.ox, oy = BM.oy, i, p, f;
  ctx.setTransform(BM.dpr, 0, 0, BM.dpr, 0, 0);
  if (t > 2.1) { BM.active = false; ctx.clearRect(0, 0, w, h); return; }
  ctx.clearRect(0, 0, w, h);

  if (t < 0.16) {
    ctx.globalCompositeOperation = "source-over";
    ctx.fillStyle = "rgba(255,246,225," + (0.55 * (1 - t / 0.16)).toFixed(3) + ")";
    ctx.fillRect(0, 0, w, h);
  }

  ctx.globalCompositeOperation = "lighter";
  if (t < 1.0) {
    var u = t, e = 1 - Math.pow(1 - u, 3);
    var rad = Math.max(8, e * Math.min(w, h) * 0.55);
    var a1 = Math.pow(1 - u, 1.3);
    var g = ctx.createRadialGradient(ox, oy, 0, ox, oy, rad);
    g.addColorStop(0, "rgba(255,248,225," + (0.95 * a1).toFixed(3) + ")");
    g.addColorStop(0.28, "rgba(255,190,90," + (0.8 * a1).toFixed(3) + ")");
    g.addColorStop(0.62, "rgba(235,90,40," + (0.45 * a1).toFixed(3) + ")");
    g.addColorStop(1, "rgba(120,30,20,0)");
    ctx.fillStyle = g;
    ctx.beginPath(); ctx.arc(ox, oy, rad, 0, TAU); ctx.fill();
  }

  ctx.globalCompositeOperation = "source-over";
  for (i = 0; i < BM.puffs.length; i++) {
    p = BM.puffs[i];
    p.age += dt;
    var pa = p.age / p.life;
    if (pa >= 1) continue;
    p.x += p.vx * dt; p.y += p.vy * dt;
    p.vx *= Math.pow(0.35, dt); p.vy *= Math.pow(0.35, dt);
    var pr = lerp(p.r0, p.r1, 1 - Math.pow(1 - pa, 2));
    var pal = 0.34 * Math.sin(Math.PI * Math.min(1, pa * 1.15));
    var pg = ctx.createRadialGradient(p.x, p.y, 0, p.x, p.y, pr);
    pg.addColorStop(0, "rgba(40,28,30," + pal.toFixed(3) + ")");
    pg.addColorStop(1, "rgba(20,16,24,0)");
    ctx.fillStyle = pg;
    ctx.beginPath(); ctx.arc(p.x, p.y, pr, 0, TAU); ctx.fill();
  }

  ctx.globalCompositeOperation = "lighter";
  for (i = 0; i < BM.rings.length; i++) {
    var rg = BM.rings[i];
    var tr = t - rg.d;
    if (tr < 0 || tr > 1.0) continue;
    var ru = tr, re = 1 - Math.pow(1 - ru, 2.6);
    ctx.lineWidth = lerp(rg.w, 1.2, ru);
    ctx.strokeStyle = "rgba(" + rg.c + "," + (0.85 * (1 - ru)).toFixed(3) + ")";
    ctx.beginPath(); ctx.arc(ox, oy, Math.max(1, re * BM.maxR * 0.62), 0, TAU); ctx.stroke();
  }

  ctx.lineCap = "round";
  for (i = 0; i < BM.parts.length; i++) {
    p = BM.parts[i];
    if (p.k !== 0) continue;
    p.age += dt;
    if (p.age >= p.life) continue;
    var drag = Math.pow(0.12, dt);
    p.vx *= drag; p.vy = p.vy * drag + 420 * dt;
    p.x += p.vx * dt; p.y += p.vy * dt;
    f = 1 - p.age / p.life;
    ctx.strokeStyle = "hsla(" + (p.h * f + 4).toFixed(0) + ",100%," + (55 + 35 * f).toFixed(0) + "%," + (f * 0.95).toFixed(3) + ")";
    ctx.lineWidth = p.s * (0.6 + f * 0.6);
    ctx.beginPath(); ctx.moveTo(p.x, p.y); ctx.lineTo(p.x - p.vx * 0.035, p.y - p.vy * 0.035); ctx.stroke();
  }

  ctx.globalCompositeOperation = "source-over";
  for (i = 0; i < BM.parts.length; i++) {
    p = BM.parts[i];
    if (p.k !== 1) continue;
    p.age += dt;
    if (p.age >= p.life) continue;
    var dr = Math.pow(0.2, dt);
    p.vx *= dr; p.vy = p.vy * dr + 300 * dt;
    p.x += p.vx * dt; p.y += p.vy * dt;
    p.rot += p.vr * dt;
    f = 1 - p.age / p.life;
    ctx.save();
    ctx.translate(p.x, p.y);
    ctx.rotate(p.rot);
    ctx.fillStyle = "rgba(196,230,255," + (0.85 * f).toFixed(3) + ")";
    ctx.fillRect(-p.sw / 2, -p.sh / 2, p.sw, p.sh);
    ctx.restore();
  }
  ctx.globalCompositeOperation = "source-over";
  raf(boomFrame);
}

var blastTimer = 0;
function blastPanel() {
  var panel = document.querySelector(".st-key-send_panel") || document.querySelector(".st-key-receive_panel");
  if (!panel) return;
  panel.classList.remove("jet-blast-return");
  panel.classList.add("jet-blast-away");
  clearTimeout(blastTimer);
  blastTimer = setTimeout(function () {
    var p2 = document.querySelector(".st-key-send_panel") || document.querySelector(".st-key-receive_panel");
    if (!p2) return;
    p2.classList.remove("jet-blast-away");
    void p2.offsetWidth;
    p2.classList.add("jet-blast-return");
    setTimeout(function () { p2.classList.remove("jet-blast-return"); }, 700);
  }, 560);
}

/* ==========================================================
   3. MODE SWITCH + 페이지 전환 (블랙홀)
   ========================================================== */
var FX = { busy: false, pendingPos: null, waiting: false, sent: false, prevPanel: "", t0: 0, failTimer: 0, emTimer: 0 };
var SUCK_SEL = ".apple-header, .st-key-tab_wrapper, .jet-send-footer";

function getGroup() { return document.querySelector('.st-key-nav_mode div[data-testid="stButtonGroup"]'); }
function isActiveBtn(btn) {
  return btn.getAttribute("data-testid") === "stBaseButton-segmented_controlActive" ||
         btn.getAttribute("aria-checked") === "true" ||
         btn.getAttribute("aria-pressed") === "true";
}
function currentPanel() {
  if (document.querySelector(".st-key-send_panel")) return "send";
  if (document.querySelector(".st-key-receive_panel")) return "receive";
  return "";
}

function syncSwitch() {
  var g = getGroup();
  if (!g) return;
  if (FX.pendingPos !== null) { g.setAttribute("data-jet-pos", String(FX.pendingPos)); return; }
  var bs = Array.prototype.slice.call(g.querySelectorAll("button"));
  var idx = -1;
  for (var i = 0; i < bs.length; i++) { if (isActiveBtn(bs[i])) { idx = i; break; } }
  if (idx >= 0) g.setAttribute("data-jet-pos", String(idx));
}

function prepOrigins() {
  var els = document.querySelectorAll(SUCK_SEL);
  var cx = window.innerWidth / 2, cy = window.innerHeight / 2;
  for (var i = 0; i < els.length; i++) {
    var r = els[i].getBoundingClientRect();
    els[i].style.setProperty("--bh-ox", (cx - r.left) + "px");
    els[i].style.setProperty("--bh-oy", (cy - r.top) + "px");
  }
}

function finishTransition() {
  clearTimeout(FX.failTimer);
  FX.waiting = false;
  prepOrigins();
  document.body.classList.remove("jet-fx-suck");
  void document.body.offsetWidth;
  document.body.classList.add("jet-fx-emerge");
  endBH();
  clearTimeout(FX.emTimer);
  FX.emTimer = setTimeout(function () {
    document.body.classList.remove("jet-fx-emerge");
    FX.busy = false;
    FX.pendingPos = null;
    FX.sent = false;
    syncSwitch();
  }, 900);
}

function onNavClick(e) {
  var g = getGroup();
  var btn = e.target && e.target.closest ? e.target.closest("button") : null;
  if (!g || !btn || !g.contains(btn)) return;
  if (isActiveBtn(btn)) return;
  if (btn.dataset.jetBypass === "1") { delete btn.dataset.jetBypass; return; }
  if (reduced) return;

  e.preventDefault();
  e.stopPropagation();
  if (e.stopImmediatePropagation) e.stopImmediatePropagation();
  if (FX.busy) return;

  var buttons = Array.prototype.slice.call(g.querySelectorAll("button"));
  var idx = buttons.indexOf(btn);
  FX.busy = true;
  FX.waiting = true;
  FX.sent = false;
  FX.t0 = now();
  FX.prevPanel = currentPanel();
  FX.pendingPos = idx;

  /* 스위치 손잡이는 즉시 부드럽게 이동 */
  g.setAttribute("data-jet-pos", String(idx));

  /* 콘텐츠와 배경이 블랙홀 중심으로 빨려 들어감 */
  prepOrigins();
  document.body.classList.remove("jet-fx-emerge");
  void document.body.offsetWidth;
  document.body.classList.add("jet-fx-suck");

  /* 스위치가 먼저 움직이는 게 보이도록 블랙홀은 살짝 늦게 열림 */
  setTimeout(startBH, 150);

  clearTimeout(FX.failTimer);
  FX.failTimer = setTimeout(finishTransition, 3600);

  setTimeout(function () {
    var g2 = getGroup();
    var bs2 = g2 ? Array.prototype.slice.call(g2.querySelectorAll("button")) : [];
    var target = bs2[idx] || btn;
    FX.sent = true;
    target.dataset.jetBypass = "1";
    target.click();
  }, 720);
}

function bindNav() {
  var g = getGroup();
  if (g && g.dataset.jetFxBound !== "1") {
    g.dataset.jetFxBound = "1";
    g.addEventListener("click", onNavClick, true);
  }
  /* 단일 모드 버튼 → 숨겨진 segmented의 비활성 옵션 클릭 → 블랙홀 전환 유지 */
  var one = document.querySelector('.jet-mode-one-btn button');
  if (one && one.dataset.jetOneBound !== "1") {
    one.dataset.jetOneBound = "1";
    one.addEventListener("click", function (e) {
      e.preventDefault();
      e.stopPropagation();
      if (e.stopImmediatePropagation) e.stopImmediatePropagation();
      var g2 = getGroup();
      if (!g2 || FX.busy) return;
      var bs = Array.prototype.slice.call(g2.querySelectorAll("button"));
      var target = null;
      for (var i = 0; i < bs.length; i++) {
        if (!isActiveBtn(bs[i])) { target = bs[i]; break; }
      }
      if (target) target.click();
    }, true);
  }
}

/* ---------- 4자리 코드 자동 조회 + 자리 입력 시 중력 빨림 효과 ---------- */
function triggerEnter(input) {
  var init = { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true };
  input.dispatchEvent(new KeyboardEvent("keydown", init));
  input.dispatchEvent(new KeyboardEvent("keypress", init));
  input.dispatchEvent(new KeyboardEvent("keyup", init));
}
function pinGravityPulse(input) {
  /* 숫자가 한 자리 입력될 때마다 중심으로 빨려 들어가는 듯한 스케일 펄스 */
  if (!input) return;
  input.style.transition = "transform 0.18s cubic-bezier(0.34, 1.4, 0.64, 1), text-shadow 0.18s ease";
  input.style.transform = "scale(0.88)";
  input.style.textShadow = "0 0 28px rgba(56, 189, 248, 0.95), 0 0 48px rgba(16, 185, 129, 0.55)";
  setTimeout(function () {
    input.style.transform = "scale(1.04)";
    setTimeout(function () {
      input.style.transform = "scale(1)";
      input.style.textShadow = "0 0 14px rgba(56, 189, 248, 0.45)";
    }, 90);
  }, 70);
}
function bindPin() {
  var input = document.querySelector('input[aria-label="4자리 전송 코드 입력"]');
  if (!input || input.dataset.autoSubmitBound === "1") return;
  input.dataset.autoSubmitBound = "1";
  var prevLen = (input.value || "").length;
  input.addEventListener("input", function () {
    var val = (input.value || "").trim();
    var len = val.length;
    if (len > prevLen && len <= 4) {
      pinGravityPulse(input);
    }
    prevLen = len;
    if (val.length < 4) { input.dataset.lastAutoSubmitted = ""; return; }
    if (/^\d{4}$/.test(val) && input.dataset.lastAutoSubmitted !== val) {
      input.dataset.lastAutoSubmitted = val;
      setTimeout(function () { triggerEnter(input); }, 30);
    }
  });
}

/* ---------- 전송 취소 버튼: 클릭 즉시 폭발 ---------- */
document.addEventListener("click", function (e) {
  var b = e.target && e.target.closest ? e.target.closest(".st-key-btn_cancel_destroy button") : null;
  if (!b) return;
  var r = b.getBoundingClientRect();
  explode(r.left + r.width / 2, r.top + r.height / 2);
  blastPanel();
}, true);

/* ---------- 드롭존: 호버 2초 후 문 열림 + 빠른 흡입 ---------- */
function bindDropZone() {
  var uploaders = document.querySelectorAll('[data-testid="stFileUploader"]');
  for (var i = 0; i < uploaders.length; i++) {
    var up = uploaders[i];
    if (up.dataset.jetDropBound === "1") continue;
    up.dataset.jetDropBound = "1";

    var sec = up.querySelector("section");
    if (sec) {
      if (!sec.querySelector(".jet-drop-door-r")) {
        var doorR = document.createElement("div");
        doorR.className = "jet-drop-door-r";
        doorR.setAttribute("aria-hidden", "true");
        sec.appendChild(doorR);
      }
      if (!sec.querySelector(".jet-drop-vortex")) {
        var vortex = document.createElement("div");
        vortex.className = "jet-drop-vortex";
        vortex.setAttribute("aria-hidden", "true");
        for (var p = 0; p < 20; p++) {
          var star = document.createElement("span");
          star.className = "jet-drop-particle";
          star.style.setProperty("--delay", (p * 0.1) + "s");
          star.style.setProperty("--x", (12 + Math.random() * 76) + "%");
          star.style.setProperty("--y", (12 + Math.random() * 76) + "%");
          vortex.appendChild(star);
        }
        sec.appendChild(vortex);
      }
    }

    (function (el) {
      el._jetDropTimer = null;
      el.addEventListener("mouseenter", function () {
        if (el._jetDropTimer) clearTimeout(el._jetDropTimer);
        el._jetDropTimer = setTimeout(function () {
          el.classList.add("jet-drop-suck");
        }, 80);
      });
      el.addEventListener("mouseleave", function () {
        if (el._jetDropTimer) { clearTimeout(el._jetDropTimer); el._jetDropTimer = null; }
        el.classList.remove("jet-drop-suck");
      });
    })(up);
  }
}

/* ---------- DOM 변화 감지 ---------- */
function onDomUpdate() {
  bindNav();
  syncSwitch();
  bindPin();
  bindDropZone();
  if (FX.waiting && FX.sent) {
    var nowPanel = currentPanel();
    if (nowPanel && nowPanel !== FX.prevPanel) {
      /* 새 패널이 그려졌으면 블랙홀에서 튀어나오기 */
      setTimeout(function () { if (FX.waiting) finishTransition(); }, 60);
    }
  }
}

var scheduled = false;
function schedule() {
  if (scheduled) return;
  scheduled = true;
  raf(function () { scheduled = false; onDomUpdate(); });
}
var observer = new MutationObserver(schedule);
observer.observe(document.body, { childList: true, subtree: true });
window.__jetFxObserver = observer;

window.__jetFx = { explode: explode, kick: onDomUpdate };
onDomUpdate();
}
"""

_FX_BOOT = """<script>
(function () {
  var p = window.parent, d = p.document, VER = "v9";
  var ENGINE = __ENGINE__;
  if (p.__jetFxVer === VER) { if (p.__jetFx && p.__jetFx.kick) { p.__jetFx.kick(); } return; }
  try {
    var s = d.createElement("script");
    s.id = "jet-fx-engine";
    s.textContent = "(" + ENGINE + ")(window);";
    d.head.appendChild(s);
  } catch (e) {}
  if (p.__jetFxVer !== VER) {
    try { (new Function("return (" + ENGINE + ")"))()(p); } catch (e) { console.error(e); }
  }
})();
</script>"""

components.html(
    _FX_BOOT.replace("__ENGINE__", json.dumps(JET_FX_ENGINE).replace("</", "<\\/")),
    height=0,
)

tab_wrapper = st.container(key="tab_wrapper")

with tab_wrapper:
    # ==========================================
    # 1. SEND MODE (파일 보내기)
    # ==========================================
    if st.session_state.current_mode == "Send":
        with st.container(key="send_panel"):
            if st.session_state.sent_code:
                meta = st.session_state.sent_file_meta
                active_code = st.session_state.sent_code

                db_transfer = get_transfer_from_db(active_code)
                if (not db_transfer) or (not meta) or ("files" not in meta):
                    st.session_state.sent_code = None
                    st.session_state.sent_file_meta = None
                    st.rerun()

                remaining_seconds = max(0, int(meta["expires_at"] - time.time()))
                rem_min = remaining_seconds // 60
                rem_sec = remaining_seconds % 60

                files_meta = meta["files"]
                file_count = len(files_meta)
                total_label = html.escape(format_size(meta["total_size"]))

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

                if file_count == 1:
                    icon, cat_name, _ = get_file_meta_info(files_meta[0]["filename"])
                    file_block = (
                        '<div class="file-info-box">'
                        f'<div class="file-icon-box">{html.escape(icon)}</div>'
                        '<div style="flex: 1; overflow: hidden;">'
                        f'<div style="font-weight: 600; color: #f8fafc; font-size: 1.05rem; text-overflow: ellipsis; white-space: nowrap; overflow: hidden;">{html.escape(files_meta[0]["filename"])}</div>'
                        f'<div style="color: #94a3b8; font-size: 0.85rem; margin-top: 3px;">{html.escape(cat_name)} • {total_label} • {meta["duration"]}분 유효</div>'
                        '</div></div>'
                    )
                else:
                    file_block = (
                        '<div class="multi-file-head">'
                        f'<span>📎 {file_count}개 파일 • 총 {total_label}</span>'
                        f'<span style="color: #94a3b8; font-weight: 500; font-size: 0.85rem;">{meta["duration"]}분 유효</span>'
                        '</div>'
                        + render_file_rows_html(files_meta, max_rows=6)
                    )

                st.markdown(f"""<div class="glass-card">
<div style="text-align: center;">
<span class="pill-badge pill-badge-success">우주 전송 준비 완료</span>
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
{file_block}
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

                    # 폭발 연출은 버튼 클릭 순간 JS가 바로 재생합니다 (엔진: __jetFx)
                    st.markdown("<br>", unsafe_allow_html=True)
                    if st.button("🗑️ 전송 취소 및 즉시 파기", use_container_width=True, key="btn_cancel_destroy"):
                        delete_transfer_from_db(active_code)
                        st.session_state.sent_code = None
                        st.session_state.sent_file_meta = None
                        st.toast("파일이 영구적으로 파기되었습니다.", icon="💥")
                        st.rerun()

                st.markdown("<br>", unsafe_allow_html=True)
                if st.button("🚀 다른 새 파일 전송하기", use_container_width=True, key="btn_send_another"):
                    st.session_state.sent_code = None
                    st.session_state.sent_file_meta = None
                    st.rerun()

            else:
                # 드롭존: 기본 Drop here, 호버 2초 후 문 열림 + 빠른 흡입
                st.markdown(
                    f"""<div style="margin-bottom: 0.4rem;">
<div style="font-size: 1.05rem; font-weight: 600; color: #e2e8f0; margin-bottom: 0.2rem;">파일을 드롭하거나 클릭하세요</div>
<div style="color: #64748b; font-size: 0.85rem;">여러 파일 동시 선택 · 합계 최대 {MAX_TOTAL_MB}MB</div>
</div>""",
                    unsafe_allow_html=True,
                )

                uploaded_files = st.file_uploader(
                    "Drop here",
                    type=None,
                    accept_multiple_files=True,
                    help=f"여러 파일을 한 번에 선택할 수 있어요 (합계 최대 {MAX_TOTAL_MB}MB)",
                    label_visibility="collapsed",
                    key="file_uploader",
                    max_upload_size=MAX_TOTAL_MB,
                )

                if uploaded_files:
                    total_size = sum(f.size for f in uploaded_files)
                    over_limit = total_size > MAX_TOTAL_BYTES
                    selected_rows = [{"filename": f.name, "filesize": f.size} for f in uploaded_files]

                    st.markdown(
                        '<div class="multi-file-head" style="margin-top: 0.2rem;">'
                        f'<span>📎 선택한 파일 {len(uploaded_files)}개</span>'
                        f'<span style="color: #94a3b8; font-weight: 500; font-size: 0.85rem;">총 {html.escape(format_size(total_size))}</span>'
                        '</div>'
                        + render_file_rows_html(selected_rows, max_rows=8),
                        unsafe_allow_html=True,
                    )

                    st.progress(
                        min(total_size / MAX_TOTAL_BYTES, 1.0),
                        text=f"{format_size(total_size)} / {MAX_TOTAL_MB} MB",
                    )
                    if over_limit:
                        st.error(
                            f"선택한 파일의 합계가 {MAX_TOTAL_MB}MB를 넘었어요 "
                            f"(현재 {format_size(total_size)}). 일부 파일을 빼고 다시 시도해 주세요."
                        )

                    st.markdown("""<div style="color: #e2e8f0; font-size: 0.95rem; font-weight: 600; margin: 1rem 0 0.5rem 0;">⚙️ 보안 및 유효 시간 설정</div>""", unsafe_allow_html=True)

                    duration_choice = st.radio(
                        "보관 유효 시간",
                        options=[10, 5, 30, 60],
                        format_func=lambda x: {
                            5: "⚡ 5분",
                            10: "⭐ 10분",
                            30: "⏱️ 30분",
                            60: "⏳ 1시간",
                        }[x],
                        index=0,
                        horizontal=True,
                        label_visibility="collapsed",
                        key="duration_choice",
                    )

                    burn_choice = st.checkbox(
                        "1회 다운로드 시 즉시 파기 (공공장소, PC방 등)",
                        value=False,
                        help="수신자가 다운로드를 완료하는 즉시 서버와 DB에서 영구 삭제됩니다. 여러 파일은 ZIP 한 번에 받기만 지원돼요.",
                        key="burn_choice",
                    )

                    st.markdown("<br>", unsafe_allow_html=True)

                    launch_label = (
                        "전송하기"
                        if len(uploaded_files) == 1
                        else f"전송중 ({len(uploaded_files)}개 파일 · 코드 & QR 생성)"
                    )
                    if st.button(launch_label, use_container_width=True, key="btn_launch", disabled=over_limit):
                        with st.spinner("우주 전송 채널 암호화 및 4자리 코드 생성 중..."):
                            code = generate_unique_code()
                            expires_at = save_transfer_to_db(
                                code=code,
                                uploaded_files=uploaded_files,
                                duration_minutes=duration_choice,
                                burn=burn_choice,
                            )

                            st.session_state.sent_code = code
                            st.session_state.sent_file_meta = {
                                "files": selected_rows,
                                "total_size": total_size,
                                "duration": duration_choice,
                                "expires_at": expires_at,
                                "burn": burn_choice,
                            }
                            st.session_state.just_launched = True
                            st.rerun()

    # ==========================================
    # 2. RECEIVE MODE (파일 받기)
    # ==========================================
    elif st.session_state.current_mode == "Receive":
        with st.container(key="receive_panel"):
            # 4자리 코드 입력 박스 하나만 표시
            if "receive_code_input" not in st.session_state:
                st.session_state.receive_code_input = url_code if url_code else ""

            code_input = st.text_input(
                "4자리 전송 코드 입력",
                max_chars=4,
                placeholder="----",
                help="숫자 4자리를 입력하면 자동으로 조회됩니다",
                key="receive_code_input",
            )

            target_code = code_input.strip()

            if target_code and len(target_code) == 4 and target_code.isdigit():
                transfer = get_transfer_from_db(target_code)

                if transfer:
                    st.session_state.pop("burned_code", None)
                    files = transfer["files"]
                    n_files = len(files)
                    burn = transfer["burn_after_download"]

                    rem_sec = max(0, int(transfer["expires_at"] - time.time()))
                    rem_m = rem_sec // 60
                    rem_s = rem_sec % 60

                    burn_tag = "1회 다운로드 즉시 파기 파일" if burn else "⏳ 시간 만료 시 자동 파기"
                    total_label = html.escape(format_size(transfer["total_size"]))

                    if n_files == 1:
                        icon, cat_name, _ = get_file_meta_info(files[0]["filename"])
                        file_block = (
                            '<div class="file-info-box" style="margin-top: 0.5rem;">'
                            f'<div class="file-icon-box">{html.escape(icon)}</div>'
                            '<div style="flex: 1; overflow: hidden;">'
                            f'<div style="font-weight: 700; color: #ffffff; font-size: 1.2rem; text-overflow: ellipsis; white-space: nowrap; overflow: hidden;">{html.escape(files[0]["filename"])}</div>'
                            f'<div style="color: #94a3b8; font-size: 0.9rem; margin-top: 4px;">{html.escape(cat_name)} • <b>{total_label}</b></div>'
                            '</div></div>'
                        )
                    else:
                        file_block = (
                            '<div class="multi-file-head" style="margin-top: 0.5rem;">'
                            f'<span>📎 {n_files}개 파일 • 총 {total_label}</span>'
                            '</div>'
                            + render_file_rows_html(files, max_rows=8)
                        )

                    st.markdown(f"""<div class="glass-card" style="border-color: rgba(56, 189, 248, 0.35);">
<div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 1rem;">
<span class="pill-badge pill-badge-success">✅ 파일 발견</span>
<span class="pill-badge pill-badge-warning">⏱️ {rem_m:02d}분 {rem_s:02d}초 후 만료</span>
</div>
{file_block}
<div style="margin-top: 1rem; font-size: 0.85rem; color: #cbd5e1; display: flex; align-items: center; gap: 8px;">
<span>🛡️ {burn_tag}</span>
<span>•</span>
<span>다운로드 횟수: {transfer["downloads_count"]}회</span>
</div>
</div>""", unsafe_allow_html=True)

                    download_clicked = False
                    if n_files == 1:
                        only = files[0]
                        blob = get_file_blob(target_code, only["id"])
                        download_clicked = st.download_button(
                            label=f"⬇️ '{only['filename']}' 다운로드 시작",
                            data=blob if blob is not None else b"",
                            file_name=only["filename"],
                            mime=only["filetype"],
                            use_container_width=True,
                            key=f"dl_{target_code}",
                        )
                    else:
                        zip_bytes = get_zip_cached(target_code, transfer["created_at"])
                        download_clicked = st.download_button(
                            label=f"📦 {n_files}개 파일 한 번에 받기 (ZIP · {format_size(len(zip_bytes))})",
                            data=zip_bytes,
                            file_name=f"JetSend_{target_code}.zip",
                            mime="application/zip",
                            use_container_width=True,
                            key=f"dlzip_{target_code}",
                        )

                        if burn:
                            st.caption("🔥 1회용 전송은 ZIP으로 한 번에 받아야 해요. 받는 즉시 모든 파일이 파기됩니다.")
                        else:
                            show_each = st.toggle("📄 파일을 하나씩 받기", key=f"each_{target_code}")
                            if show_each:
                                with st.container(key="each_files"):
                                    for f in files:
                                        f_blob = get_file_blob(target_code, f["id"])
                                        f_icon, _, _ = get_file_meta_info(f["filename"])
                                        each_clicked = st.download_button(
                                            label=f"{f_icon} {f['filename']} · {format_size(f['filesize'])}",
                                            data=f_blob if f_blob is not None else b"",
                                            file_name=f["filename"],
                                            mime=f["filetype"],
                                            use_container_width=True,
                                            key=f"dlf_{f['id']}",
                                        )
                                        if each_clicked:
                                            record_download_in_db(target_code)
                                            st.toast(f"'{f['filename']}' 다운로드를 시작했어요.", icon="⬇️")

                    if download_clicked:
                        record_download_in_db(target_code)
                        if burn:
                            st.session_state.pop("_zip_cache", None)
                            st.session_state.burned_code = target_code
                            show_destruction_burst()
                            st.balloons()
                            st.success("다운로드가 완료되었으며, 보안 설정에 따라 파일이 우주에서 즉시 파기되었습니다.")
                        else:
                            st.balloons()
                            st.success("다운로드가 시작되었습니다.")

                elif st.session_state.get("burned_code") == target_code:
                    st.markdown("""<div class="glass-card" style="border-color: rgba(251, 146, 60, 0.4); text-align: center;">
<div style="font-size: 2.5rem; margin-bottom: 0.5rem;">💥</div>
<h4 style="color: #fb923c; margin-top: 0; font-size: 1.15rem;">1회용 파일이 파기되었습니다</h4>
<p style="color: #94a3b8; font-size: 0.9rem; margin: 0.5rem 0 0 0;">다운로드가 끝나 서버에서 흔적 없이 삭제되었어요.</p>
</div>""", unsafe_allow_html=True)

                else:
                    safe_target_code = html.escape(target_code)
                    st.markdown(f"""<div class="glass-card" style="border-color: rgba(239, 68, 68, 0.4); text-align: center;">
<div style="font-size: 2.5rem; margin-bottom: 0.5rem;">🌌</div>
<h4 style="color: #f87171; margin-top: 0; font-size: 1.15rem;">파일을 찾을 수 없습니다</h4>
<p style="color: #94a3b8; font-size: 0.9rem; margin: 0.5rem 0 0 0;">코드 [<b>{safe_target_code}</b>]에 해당하는 파일이 없거나, 유효시간이 만료되어 안전하게 즉시 파기되었습니다.<br>4자리 코드를 다시 확인해 주세요.</p>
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
 | Contact: korean5474@naver.com 
</div>""", unsafe_allow_html=True)
