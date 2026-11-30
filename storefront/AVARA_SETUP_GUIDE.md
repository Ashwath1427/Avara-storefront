# AVARA setup guide

## Download and install

1. Download AVARA from the website's Download section. There is one installer per system, the same for every plan. Sign in, or create a free account, first: the download starts as soon as you are signed in. Each card shows the installer's SHA-256; to check your file, run `Get-FileHash <file>` in PowerShell (Windows) or `shasum -a 256 <file>` in Terminal (Mac) and compare.
2. Windows: run `AVARA-…-windows-setup.exe`. Mac (Apple Silicon, macOS 14 or later): open the DMG and drag AVARA to Applications.
3. Open AVARA and choose your plan. AVARA shows a one-time code such as `AVR-7F3K-92QD`.
4. Email the code to the AVARA owner at kasula.ashwath3180076@gmail.com and pay by cash or UPI. Keep AVARA open and online; it unlocks itself after approval and shows your plan and expiry.
5. The code works once, only on this computer, and expires after 48 hours unapproved. Changing the plan before approval gives a new code.

## Choose one AI option

- **Groq:** create a key at [Groq API Keys](https://console.groq.com/keys).
- **Gemini:** create a key at [Google AI Studio](https://aistudio.google.com/app/apikey).
- **Local AI:** install [Ollama](https://ollama.com/download), download a compatible model from its [model library](https://ollama.com/library), and keep Ollama running.

Use the welcome setup or **Settings → AI & voice** to choose your provider, save its key or model, and test a simple chat. You need only one AI option. Groq/Gemini require internet and have their own limits or charges. Local models need sufficient computer resources. Optional voice, image, video, Google, and other integrations have separate setup requirements.

Enter API keys only in AVARA's local setup/settings. Never send passwords, activation tokens, or API keys in public messages or screenshots.

## Talk to AVARA (hands-free)

**Quick commands** are done instantly:
- "Open ChatGPT and make an image of an apple" or "ask ChatGPT …": your request is sent to ChatGPT. Sign in to ChatGPT in your browser once.
- "Search Google for …", "search YouTube for …", "open my Downloads folder".
- "Open Notepad and type …". Add "and save it on my desktop" to save it as a file.

**Dictation:**
- Click into any box and say **"AVARA, type"**. Each phrase is typed as you pause.
- While dictating: "new line", "full stop", "comma", "question mark", "delete that", "select all", "send it".
- Say **"stop typing"** to finish.
- AVARA never types into a password box, and pauses if you switch windows.

**Longer tasks** ("open Gemini and make a video…") are done step by step on your screen. They take a few minutes, and stop with a clear reason if a login, paywall or pop-up blocks them. Some sites need their own paid plan, for example video in Gemini.

**AVARA just does what you ask.** It asks first only before **spending money**, or before a **public or permanent step your command did not ask for**.

Say **"stop"** at any time to stop a task.

## Approval and subscriptions

Monthly Basic is ₹150 and monthly Pro is ₹200. Six-month Basic is ₹1,000 and six-month Pro is ₹1,400. Plans last 30 or 180 days from approval; renewing early adds to the current expiry.

AVARA keeps a signed copy of its last plan check and works offline for up to 7 days (never past the plan's expiry), then needs to re-check online. The owner can pause, continue, renew, cancel, change or extend a plan. Existing customers who install the new version on the same computer and user keep their plan automatically.

## Source ZIPs only

Older source ZIPs require 64-bit Python 3.11 or newer. Use the [Windows](https://www.python.org/downloads/windows/) or [macOS](https://www.python.org/downloads/macos/) Python download page. Use a Python version supported by the release dependencies; the newest version is not automatically compatible with every package. On Windows enable Add Python to PATH. Extract the entire ZIP and follow START_HERE.txt or the supplied START_AVARA_WINDOWS.bat / START_AVARA_MAC.command launcher. These steps do not apply to packaged EXE/DMG downloads.

## Mac permissions and testing

Screen understanding, microphone, camera, and app control may need the corresponding macOS permissions. Review each request yourself. Windows-specific automation is not guaranteed on macOS. Mac availability in the storefront does not mean every feature has been tested on both Mac architectures.

## Troubleshooting and uninstall

- Download not available: sign in first. If you are signed in, the release may still be uploading or the download is busy; try again in a minute, or contact the owner.
- Mac compatibility: the current release requires Apple Silicon and macOS 14 or later.
- Plan check cannot connect: confirm internet access and wait a minute for the service to wake. If it persists, send the owner your code and a redacted log.
- AI offline: test your chosen provider, key, quota, or running Ollama model.
- Startup failure: read AVARA's log under Local AppData/AVARA/logs on Windows or Library/Application Support/AVARA/logs on Mac. Share only a redacted error excerpt.
- AVARA window is blank on Windows 10: install Microsoft's free WebView2 Runtime when the installer offers it (or from microsoft.com/edge/webview2), then start AVARA again.
- Unrecognized publisher warnings: download AVARA only from the official website. Stop if the source is uncertain; do not disable system protection.
- Windows packaged install: use Settings → Apps → Installed apps and the AVARA uninstaller if provided by your release. Mac: quit AVARA and remove its app from Applications. Saved user data may remain.
- Older source ZIPs: use the included UNINSTALL_AVARA_WINDOWS.bat/UNINSTALL_AVARA.ps1 only for that installation. Do not remove shared Python, Node.js, or Ollama just to uninstall AVARA.

Before relying on optional features, verify them in Settings/Diagnostics and perform a small real action. A successful app launch does not prove every connected service works.

There is one installer for every plan. Your approved plan decides which features and limits you get.
