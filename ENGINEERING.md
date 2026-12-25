# AI Controller — Engineering Narrative

*A portfolio piece for reviewers and hiring managers. This is the "how it works and why it's hard" story behind the controller stack and its Tahuti voice agent.*

---

## What this is

AI Controller turns a **wired Xbox controller into a full keyboard + mouse + voice input device for Linux** — and layers a **voice-driven AI agent (Tahuti)** on top. It is a real, daily-used accessibility product.

The stack:

- **Hardware input** — Xbox controller → desktop events via udev rules, AntiMicroX profile mapping, xdotool injection, and pynput hotkey listening.
- **Push-to-talk dictation** — hold Right Trigger, speak, release → Groq Whisper STT → text typed into the focused window.
- **Voice responses** — edge-tts / Piper / Kokoro TTS spoken back over the headset.
- **Floating keyboard + HUD** — GTK3 overlays that inject keystrokes without stealing focus.
- **Profile auto-switching** — the same controller behaves differently in desktop / browser / YouTube TV, based on the focused window.
- **Voice agent (Tahuti)** — a headless goal runner backed by Meta Muse computer-use models, with an on-screen avatar and approval cards.
- **Slash commands** — a voice-driven command registry that runs instantly without hitting an LLM.

---

## The hard problems, in engineering terms

### 1. Voice as a first-class input method, not an afterthought

Most "controller → desktop" projects map buttons to keys and stop. This one treats dictation like a walkie-talkie (hold-to-talk), routes audio through a FastAPI voice bridge, and transcribes with Groq Whisper. The hard part is *reliability*: focus guard (xdotool fires blind at whatever is focused — input lands silently in the wrong place), a 1px settle wiggle before clicks to wake stale hover targets, and a crash-safe PTT listener that waits for the X display at boot instead of dying.

### 2. An agent that fails closed on a shared desktop

Tahuti can open websites, launch apps, and (through Sensei) run real work — but anything that changes the desktop lands as a **yes/no approval card first**. Unattended, it fails closed: no human → hard deny. Screenshots are deleted from `/tmp` after reading. A refusal is *reported back to the model* (`REFUSED: …`) so it stops instead of retrying.

### 3. Voice → harness, not voice → toy

Tahuti is deliberately a *frontend*, not a second brain. It routes goals through `tahuti_agent_pane.py`, which spawns a headless **Sensei** (the full `master-ai-cli` agent harness) in a tmux session and hands it the goal over file-based IPC (inbox/outbox JSON). The voice agent delegates to the full harness — shell, browser, git, code edits — instead of reimplementing a 10-tool subset. Model selection follows Sensei's pinned model, with a Muse fallback.

### 4. A computer-use bridge that Meta's own recipe didn't ship

Meta's published "computer use" cookbook drives a throwaway Docker sandbox ("the model never touches your machine"). Their macOS recipe drives a real Mac. **There was no Linux equivalent that drives a real desktop.** Tahuti built it: `tahuti_desktop.py` (screenshot / click / move / type / key / run-command primitives) + `tahuti_mcp.py` (MCP server whose tool names match Meta's exactly, so the published prompt works verbatim). This was accepted to the **Meta Global AI Developer Hackathon** (Indie Dev Track).

### 5. A dozen systemd services that keep each other alive

`ptt-pynput`, `voice-bridge`, `ai-slide-keyboard`, `controller-legend`, `antimicrox-autoload`, `xone-driver-guard`, `gip-audio-watchdog`, and more — each with crash recovery, plus udev rules to guard against USB autosuspend and conflicting in-kernel drivers.

---

## Why it matters for a hiring decision

This is not a wrapper. It is:

- **HCI / accessibility engineering** — controller + voice + overlay UI, daily-used, tuned for limited mobility.
- **Voice agent architecture** — STT → routing → agent → TTS, with a clean frontend/harness split.
- **Agentic computer use** — real desktop control with fail-closed safety, at a time when "computer use" is a paid feature elsewhere.
- **Systems engineering** — udev, systemd, xdotool, GTK3, FastAPI, multiple local TTS engines.

In reviewer vocabulary: human-computer interaction, accessibility, ASR/STT/TTS, voice-agent orchestration, agentic computer use, safety-gated automation, Linux systems engineering.

---

## By the numbers

| Metric | Count |
|---|---|
| Systemd user services | 12+ |
| Tahuti goal runner | ~4,400 lines |
| Computer-use MCP tools | matches Meta's spec verbatim |
| Voice engines supported | 3 (Kokoro local, Piper local, Edge TTS cloud) |
| Hackathon outcome | Accepted (Meta Global AI Developer Hackathon) |
