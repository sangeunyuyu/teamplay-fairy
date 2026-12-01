# ✦ Jet Send Star

<div align="center">

**Zero-Login, Ephemeral File Transfer with 4-Digit Codes & Instant QR Sharing**

![Python](https://img.shields.io/badge/Python-3.10+-3776AB?style=for-the-badge&logo=python&logoColor=white)
![Streamlit](https://img.shields.io/badge/Streamlit-1.40+-FF4B4B?style=for-the-badge&logo=streamlit&logoColor=white)
![SQLite3](https://img.shields.io/badge/SQLite3-Embedded-003B57?style=for-the-badge&logo=sqlite&logoColor=white)

*Built for frictionless classroom, seminar, and public-PC file sharing—no USB drives, no account logins, and automatic self-destruction.*

</div>

---

## 🌌 Overview

Have you ever needed to open slides or documents on a shared classroom or conference PC, only to hesitate before logging into your personal email, cloud drive, or messenger—or plugging in a USB stick?

**Jet Send Star** eliminates that friction. It is a lightweight, zero-login web application built with **Streamlit** and **SQLite3** that lets you transfer files across devices in seconds using a simple **4-digit numeric code** or a **scannable QR code**. Once the timer expires—or immediately after a single download—the file is permanently wiped from the database.

---

## ✨ Key Features

- **Zero-Login 4-Digit Transfer Codes**: Upload any file and immediately receive a unique 4-digit code (`1000`–`9999`) for effortless entry on a presentation computer.
- **Instant QR Code & Deep-Link Sharing**: Automatically generates a QR code and direct URL (`?code=XXXX`) that opens the Receive tab pre-filled with your transfer code.
- **Auto-Destruct Expiration Timers**: Choose how long the file stays alive—**5, 10, 30, or 60 minutes**—with automatic cleanup of expired records.
- **Burn After Download**: Enable 1-time download mode to permanently delete the file from the database the moment it is downloaded, plus a manual **Destroy Now** option for senders.
- **Smart File Recognition**: Automatically identifies file categories (Presentations, PDFs, Documents, Archives, Images, Video, Audio) with clear size and status badges.
- **Cosmic Glassmorphism UI**: Features an Apple-inspired dark glassmorphic interface with animated nebula glows, a twinkling starfield, shooting stars, and a centered monospace PIN input.

---

## 🛠️ Tech Stack

| Layer | Technology | Role |
| :--- | :--- | :--- |
| **Web Framework & UI** | `Streamlit` (`>=1.40.0`) | Segmented mode switching, file upload/download widgets, query parameter routing, and session state |
| **Styling & Motion** | Custom HTML5 / CSS3 | Glassmorphism cards, keyframe cosmic animations, `Plus Jakarta Sans` & `JetBrains Mono` typography |
| **Database** | `SQLite3` (Standard Library) | Zero-config embedded storage (`jetsend.db`) for file BLOBs, expiration timestamps, and download counters |
| **QR Generation** | `qrcode[pil]`, `Pillow` | In-memory PNG QR code generation for mobile and cross-device scanning |
| **Networking** | `socket` (Standard Library) | Local network IP detection for instant LAN-based device-to-device sharing |

---

## 🚀 Getting Started (Local Setup)

### 1. Clone the Repository
```bash
git clone https://github.com/sangeunyuyu/teamplay-fairy.git
cd teamplay-fairy
```

### 2. Install Dependencies
```bash
pip install -r requirements.txt
```

### 3. Run the App
```bash
streamlit run app.py
```
Open your browser to `http://localhost:8501` (or use the Network URL displayed in the terminal to connect from another device on the same Wi-Fi/LAN).

---

## 📖 How to Use

### 📤 Sending a File
1. Select the **`🚀 파일 보내기 (Send)`** tab.
2. Drag and drop (or browse to select) the file you want to share.
3. Choose an **expiration duration** (`5`, `10`, `30`, or `60` minutes).
4. *(Optional)* Check **Burn After Download** (`1회 다운로드 즉시 영구 파기`) to delete the file immediately after one download.
5. Click **Launch (`✦ 우주로 초고속 발사`)** to generate your **4-digit code**, **QR code**, and **direct link**.
6. You can cancel and permanently erase the file at any time using the **Delete (`🗑️ 전송 취소 및 즉시 파기`)** button.

### 📥 Receiving a File
1. Select the **`📥 파일 받기 (Receive)`** tab—or simply scan the sender's **QR code** / open the direct `?code=XXXX` link to jump straight in.
2. Enter the **4-digit code** in the centered PIN box.
3. Review the file name, category, file size, and remaining expiration countdown.
4. Click **Download (`⬇️ ... 다운로드 시작`)** to save the file to your device.

---

## 🌐 Deploying to the Web (Streamlit Community Cloud)

1. Push `app.py`, `requirements.txt`, and `README.md` to a public GitHub repository.
2. Go to [share.streamlit.io](https://share.streamlit.io) and sign in with GitHub.
3. Click **Create app**, select your repository and branch, and set the main file path to `app.py`.
4. Click **Deploy**—Streamlit Cloud will automatically install packages from `requirements.txt` and publish your live URL.

> **Note on Deployed QR Links**: When running locally, `app.py` constructs QR/share links using `http://<local_ip>:8501/?code=XXXX`. For public cloud deployments, updating `transfer_url` to use your deployed HTTPS domain will make QR codes work from any external network.

---

## 📁 Project Structure

```text
├── app.py              # Main Streamlit application, SQLite3 storage, QR generator & Cosmic CSS
├── requirements.txt    # Python dependencies for local & cloud deployment
├── README.md           # Project overview, usage guide & deployment instructions
└── .gitignore          # Excludes local SQLite DB (*.db), cache, and virtual environments
```
