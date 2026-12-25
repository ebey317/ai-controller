#!/usr/bin/env bash
# AI Controller — Consumer installer
# Run: bash install.sh
# Sets up a standalone, reboot-safe AI Controller on Linux (Ubuntu/Mint/Debian).
# Requires: wired Xbox Series X/S controller, Groq API key, and internet access.

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INSTALL_DIR="${HOME}/ai-controller"
CONFIG_DIR="${HOME}/.config/ai-controller"
SERVICE_DIR="${HOME}/.config/systemd/user"
ANTIMICROX_PROFILE_DIR="${HOME}/.config/antimicrox"

SERVICES=(
    antimicrox-autoload.service
    f13-xmodmap-heal.service
    controller-legend.service
    ptt-pynput.service
    voice-bridge.service
    ai-slide-keyboard.service
    a-button-double-tap-enter.service
    gip-audio-watchdog.service
    # Headless twins (opt-in, installed disabled like everything else — the
    # launcher starts either the GUI pair or the headless pair, never both).
    ptt-pynput-headless.service
    voice-bridge-headless.service
    # Tahuti runner (opt-in, installed disabled — start it to drain the goal
    # queue with Muse Wonder; the launcher owns enablement like the rest).
    ai-controller-goal-runner.service
)

# Optional services are only advertised/installed when their unit templates
# are present in this checkout. This keeps a partial source tree honest while
# preserving launcher-only startup for every installed unit.
OPTIONAL_SERVICES=(
    ptt-pynput-headless.service
    voice-bridge-headless.service
    ai-controller-goal-runner.service
)
for svc in "${OPTIONAL_SERVICES[@]}"; do
    if [[ -f "${REPO_DIR}/systemd/${svc}" ]]; then
        # already in SERVICES above; only add if somehow missing
        [[ " ${SERVICES[*]} " == *" ${svc} "* ]] || SERVICES+=("${svc}")
    else
        case "${svc}" in
            ai-controller-goal-runner.service)
                echo "WARNING: Tahuti goal runner not installed: missing systemd/${svc}; this checkout does not provide the service unit." >&2
                ;;
            *)
                echo "WARNING: optional headless service not installed: missing systemd/${svc}." >&2
                ;;
        esac
    fi
done

for svc in "${SERVICES[@]}"; do
    if [[ ! -f "${REPO_DIR}/systemd/${svc}" ]]; then
        echo "ERROR: required systemd template missing: systemd/${svc}" >&2
        exit 1
    fi
done

echo "======================================"
echo "  AI Controller Installer"
echo "======================================"
echo ""
echo "⚠️  PREREQUISITES: You need a Groq API key (free at https://console.groq.com/keys)"
echo "   and an active internet connection for voice dictation to work."
echo ""

# ── 1. OS CHECK ──────────────────────────────────────────────────────────────
if [[ "$OSTYPE" != "linux-gnu"* ]]; then
    echo "ERROR: This installer supports Linux only (macOS/Windows have their own" >&2
    echo "       native AI Controller apps -- this one is X11/systemd-based)." >&2
    echo "       $OSTYPE is not supported." >&2
    exit 1
fi

# ── 1a. PACKAGE MANAGER DETECTION ────────────────────────────────────────────
# Everything below this used to assume apt (Debian/Ubuntu/Mint) unconditionally.
# Detect the real package manager so the same installer works across the
# major Linux families, not just one. Package names verified against
# Debian/Ubuntu repos directly on this machine; the dnf/pacman/zypper lists
# are the standard equivalents for each distro's own repos but have NOT been
# run on an actual Fedora/Arch/openSUSE box -- flag any mismatch you hit.
if command -v apt-get &>/dev/null; then
    PKG_MANAGER="apt"
elif command -v dnf &>/dev/null; then
    PKG_MANAGER="dnf"
elif command -v pacman &>/dev/null; then
    PKG_MANAGER="pacman"
elif command -v zypper &>/dev/null; then
    PKG_MANAGER="zypper"
else
    echo "ERROR: no supported package manager found (apt/dnf/pacman/zypper)." >&2
    echo "       Install dependencies manually, then re-run with AI_CONTROLLER_SKIP_DEPS=1." >&2
    exit 1
fi

echo "→ Platform: Linux (package manager: ${PKG_MANAGER})"

# ── 1b. WAYLAND CHECK ────────────────────────────────────────────────────────
if [[ "${XDG_SESSION_TYPE:-}" == "wayland" ]]; then
    echo "⚠️  WARNING: Wayland session detected."
    echo "   AI Controller uses xdotool and xclip, which require X11."
    echo "   On Wayland, text injection and clipboard may not work."
    echo "   For best results, log in with an Xorg/X11 session."
    echo ""
fi

# ── 2. INSTALL SYSTEM DEPENDENCIES ───────────────────────────────────────────
if [[ "${AI_CONTROLLER_SKIP_DEPS:-}" == "1" ]]; then
    echo "→ Skipping system dependencies (AI_CONTROLLER_SKIP_DEPS=1)"
else
    echo "→ Installing system packages via ${PKG_MANAGER} (you may be asked for sudo password)..."
    # antimicrox is often missing or outdated in non-Debian repos (e.g. not in
    # core Fedora/Arch/openSUSE repos at all on many releases) -- that's fine,
    # controller-profile-switcher.sh already falls back to a bundled/extracted
    # AppImage if the `antimicrox` binary isn't on PATH, so a failure to
    # install just that one package here is not fatal the way the others are.
    case "$PKG_MANAGER" in
        apt)
            sudo apt-get update -qq
            # 2026-09-09: x11-xserver-utils (xmodmap) and speech-dispatcher
            # (spd-say) were used throughout scripts/ (F13 keymap healing,
            # the last-resort TTS fallback) but never provisioned here --
            # silently no-op on a fresh install, same bug class as the
            # python-xlib gap already fixed in requirements.txt.
            sudo apt-get install -y -qq \
                python3 python3-venv python3-pip python3-dev \
                libgirepository1.0-dev libcairo2-dev python3-gi python3-gi-cairo gir1.2-gtk-3.0 \
                xdotool xclip curl antimicrox pulseaudio-utils mpv wget git libportaudio2 libnotify-bin rofi \
                x11-xserver-utils speech-dispatcher || {
                echo "ERROR: failed to install system packages" >&2
                exit 1
            }
            ;;
        dnf)
            sudo dnf install -y \
                python3 python3-pip python3-devel \
                gobject-introspection-devel cairo-devel python3-gobject python3-gobject-base gtk3 \
                xdotool xclip curl pulseaudio-utils mpv wget git portaudio libnotify rofi \
                xorg-x11-server-utils speech-dispatcher || {
                echo "ERROR: failed to install system packages" >&2
                exit 1
            }
            sudo dnf install -y antimicrox || echo "  (antimicrox not in repos -- falling back to bundled AppImage)"
            ;;
        pacman)
            sudo pacman -Sy --noconfirm \
                python python-pip \
                gobject-introspection cairo python-gobject gtk3 \
                xdotool xclip curl pulseaudio wget git portaudio libnotify rofi \
                xorg-xmodmap speech-dispatcher || {
                echo "ERROR: failed to install system packages" >&2
                exit 1
            }
            sudo pacman -S --noconfirm antimicrox || echo "  (antimicrox not in core/extra -- try the AUR, or falling back to bundled AppImage)"
            ;;
        zypper)
            sudo zypper --non-interactive install \
                python3 python3-pip python3-devel \
                gobject-introspection-devel cairo-devel python3-gobject python3-gobject-cairo gtk3 \
                xdotool xclip curl pulseaudio-utils mpv wget git portaudio libnotify-tools rofi \
                xorg-x11-server-utils speech-dispatcher || {
                echo "ERROR: failed to install system packages" >&2
                exit 1
            }
            sudo zypper --non-interactive install antimicrox || echo "  (antimicrox not in repos -- falling back to bundled AppImage)"
            ;;
    esac
fi

# ── 3. COPY REPO TO INSTALL LOCATION ─────────────────────────────────────────
echo "→ Installing AI Controller to ${INSTALL_DIR}..."
mkdir -p "${INSTALL_DIR}"
if [[ "${REPO_DIR}" == "${INSTALL_DIR}" ]]; then
    echo "ERROR: installer source and destination are identical; refusing destructive copy." >&2
    exit 1
fi
# Use rsync if available, otherwise copy core files.
if command -v rsync &>/dev/null; then
    rsync -a --delete \
        --exclude='.git' \
        --exclude='__pycache__' \
        --exclude='deprecated' \
        --exclude='scripts/extra' \
        --exclude='scripts/install.sh' \
        --exclude='scripts/controller-detect.sh' \
        --exclude='scripts/push-to-talk.sh' \
        "${REPO_DIR}/" "${INSTALL_DIR}/"
else
    rm -rf "${INSTALL_DIR:?}/"{scripts,profiles,systemd,docs,voices,assets,README.md,install.sh}
    cp -r "${REPO_DIR}/scripts" "${INSTALL_DIR}/"
    cp -r "${REPO_DIR}/profiles" "${INSTALL_DIR}/"
    cp -r "${REPO_DIR}/systemd" "${INSTALL_DIR}/"
    cp -r "${REPO_DIR}/docs" "${INSTALL_DIR}/" 2>/dev/null || true
    cp -r "${REPO_DIR}/voices" "${INSTALL_DIR}/" 2>/dev/null || true
    # 2026-11-02: assets/ (avatar portraits) must be copied so the avatar
    # picker in setup can find tahuti, seba, kunoichi, ogun portraits.
    cp -r "${REPO_DIR}/assets" "${INSTALL_DIR}/" 2>/dev/null || true
    cp "${REPO_DIR}/README.md" "${INSTALL_DIR}/" 2>/dev/null || true
fi

# ── 4. PYTHON VENV + PIP DEPENDENCIES ────────────────────────────────────────
echo "→ Creating Python virtual environment..."
# --system-site-packages lets the venv use the distro's python3-gi/pygi packages
# so we don't have to build PyGObject from source on every install.
python3 -m venv --system-site-packages "${INSTALL_DIR}/.venv"
"${INSTALL_DIR}/.venv/bin/pip" install --quiet --upgrade pip
# requirements.txt is the single source of truth for deps -- do not hardcode
# a package list here, it will silently drift out of sync (it already had,
# twice: evdev and pycairo were both missing from a duplicate list that used
# to live here, which is exactly what let the venv ship broken).
"${INSTALL_DIR}/.venv/bin/pip" install --quiet -r "${REPO_DIR}/requirements.txt"

# ── 5. PROMPT FOR GROQ API KEY ───────────────────────────────────────────────
echo ""
mkdir -p "${CONFIG_DIR}"
CONFIG_FILE="${CONFIG_DIR}/config.env"

if [[ -f "${CONFIG_FILE}" ]]; then
    echo "Found existing config at ${CONFIG_FILE}"
fi

GROQ_KEY=""
if [[ -f "${CONFIG_FILE}" ]]; then
    # shellcheck source=/dev/null
    GROQ_KEY=$(set -a; source "${CONFIG_FILE}" 2>/dev/null; echo "${GROQ_API_KEY:-}")
fi

# Allow non-interactive installs and testing via environment variable.
GROQ_KEY="${GROQ_API_KEY:-${GROQ_KEY}}"

if [[ -z "${GROQ_KEY}" ]]; then
    read -rp "Enter your Groq API key (get one at https://console.groq.com/keys): " GROQ_KEY
fi

if [[ -z "${GROQ_KEY}" ]]; then
    echo ""
    echo "======================================"
    echo "  ⚠️  CRITICAL: NO GROQ API KEY PROVIDED"
    echo "======================================"
    echo "Voice dictation will NOT work without a Groq API key."
    echo "Get a free key at: https://console.groq.com/keys"
    echo "Then add it to ${CONFIG_FILE}:"
    echo "  GROQ_API_KEY=your_key_here"
    echo ""
    echo "Would you like to enter it now? [Y/n]"
    read -rp "> " retry_key
    if [[ ! "$retry_key" =~ ^[Nn]$ ]]; then
        read -rp "Enter your Groq API key: " GROQ_KEY
    fi
fi

if [[ -z "${GROQ_KEY}" ]]; then
    echo "ERROR: No Groq API key provided. STT will not work." >&2
    echo "       Get a free key at https://console.groq.com/keys" >&2
    echo "       Then re-run install or add GROQ_API_KEY=... to ${CONFIG_FILE}" >&2
fi

# ── 6. WRITE CONFIG ──────────────────────────────────────────────────────────
cat > "${CONFIG_FILE}" <<EOF
# AI Controller configuration
AI_CONTROLLER_DIR=${INSTALL_DIR}
GROQ_API_KEY=${GROQ_KEY}
# Optional: override default PulseAudio devices
# AUDIO_INPUT=alsa_input.usb-Microsoft_Controller_....mono-fallback
# AUDIO_OUTPUT=alsa_output.usb-Microsoft_Controller_....stereo-fallback
EOF
chmod 600 "${CONFIG_FILE}"

# ── 6b. FIRST-RUN VOICE & AVATAR SETUP ────────────────────────────────────────
# Offer the user a chance to pick their avatar and tune voices before first use.
# This runs the setup wizard in a focused "first-run" mode.
echo ""
echo "── First-Run Voice & Avatar Setup ──"
echo "AI Controller includes a roster of avatar portraits (Tahuti, Seba, Kunoichi,"
echo "Ogun) and lets you tune the voice for each. The default is Tahuti (Kokoro"
echo "engine, am_onyx voice). You can change this now or later via the SETUP"
echo "button on the floating keyboard."
echo ""
read -rp "Run first-run avatar & voice setup now? [Y/n] " first_run_setup
if [[ ! "$first_run_setup" =~ ^[Nn]$ ]]; then
    echo "→ Launching setup wizard..."
    # Set up environment so the wizard finds the installed files
    export AI_CONTROLLER_DIR="${INSTALL_DIR}"
    export AI_CONTROLLER_VOICE_PROFILES="${CONFIG_DIR}/voice-profiles.json"
    export AI_CONTROLLER_AVATARS_DIR="${INSTALL_DIR}/assets/avatars"
    # Run the wizard interactively - user navigates menus themselves
    "${INSTALL_DIR}/.venv/bin/python3" "${INSTALL_DIR}/scripts/controller_setup.py"
else
    echo "→ Skipped. Run setup anytime with:"
    echo "  ${INSTALL_DIR}/.venv/bin/python3 ${INSTALL_DIR}/scripts/controller_setup.py"
    echo "  Or click SETUP on the floating keyboard (View button on controller)."
fi

# ── 7. INSTALL ANTIDOTE PROFILES ─────────────────────────────────────────────
# NOTE: the layout consolidated to a single general-purpose profile — every
# mode (desktop/browser/IPTV/YouTube TV) points at the same .amgp file, per
# controller-profile-switcher.sh. The old per-mode ai-*.amgp filenames this
# installer used to expect no longer exist in the repo.
echo "→ Installing AntiMicroX profiles..."
mkdir -p "${ANTIMICROX_PROFILE_DIR}"
cp "${INSTALL_DIR}/profiles/dont delete .gamecontroller.amgp" "${ANTIMICROX_PROFILE_DIR}/"
# Replace __AI_CONTROLLER_DIR__ placeholder with the actual install path.
sed -i "s|__AI_CONTROLLER_DIR__|${INSTALL_DIR}|g" "${ANTIMICROX_PROFILE_DIR}/dont delete .gamecontroller.amgp"

# ── 8. XONE DRIVER ENFORCEMENT + UDEV RULES ───────────────────────────────────
# The in-kernel xpad driver steals Xbox Series X/S controllers from xone and
# breaks both headset audio and input events. We hard-block xpad and install a
# boot-time guard. This modifies /etc/modprobe.d and rebuilds the initramfs,
# so we ask for consent first.
#
# The initramfs rebuild command is distro-specific -- update-initramfs only
# exists on Debian/Ubuntu family. dracut (Fedora/openSUSE) and mkinitcpio
# (Arch) are the equivalents everywhere else.
case "$PKG_MANAGER" in
    apt)              INITRAMFS_CMD="update-initramfs -u -k all" ;;
    dnf|zypper)       INITRAMFS_CMD="dracut -f" ;;
    pacman)           INITRAMFS_CMD="mkinitcpio -P" ;;
    *)                INITRAMFS_CMD="update-initramfs -u -k all" ;;
esac

echo ""
echo "── Driver Enforcement ──"
echo "The in-kernel xpad driver conflicts with xone (needed for Xbox Series X/S"
echo "headset audio). The installer can blacklist xpad and install a boot-time"
echo "guard. This will run '${INITRAMFS_CMD}' and modify system config."
echo ""
read -rp "Install xpad blacklist + xone driver guard? [y/N] " xone_consent

if [[ "$xone_consent" =~ ^[Yy]$ ]]; then
    echo "→ Enforcing xone-only Xbox controller driver (graphical password prompt)..."
    DISPLAY="${DISPLAY:-:0}" pkexec bash -c "
        cp '${REPO_DIR}/config/xone-blacklist.conf' /etc/modprobe.d/xone-blacklist.conf &&
        ${INITRAMFS_CMD} &&
        install -m 755 '${INSTALL_DIR}/scripts/xone-driver-guard.sh' /usr/local/bin/xone-driver-guard.sh &&
        cp '${REPO_DIR}/systemd/xone-driver-guard.service' /etc/systemd/system/xone-driver-guard.service &&
        systemctl daemon-reload &&
        systemctl enable --now xone-driver-guard.service
    " || echo "WARNING: xone driver enforcement step failed — controller/headset may still use xpad" >&2
else
    echo "→ Skipped xone driver enforcement. You can install it later with:"
    echo "  sudo cp '${REPO_DIR}/config/xone-blacklist.conf' /etc/modprobe.d/xone-blacklist.conf"
    echo "  sudo ${INITRAMFS_CMD}"
fi

# ── 8b. UDEV RULE + DEVICE ACCESS ─────────────────────────────────────────────
# AntiMicroX creates uinput devices that need per-user ACLs so systemd user
# services (ptt-pynput) can read/write them. Without the uaccess tag + input
# group membership, evdev.list_devices() silently drops them and PTT breaks.
echo "→ Installing udev rule + device access for antimicrox virtual devices..."
DISPLAY="${DISPLAY:-:0}" pkexec bash -c "
    cp '${REPO_DIR}/udev/90-antimicrox.rules' /etc/udev/rules.d/90-antimicrox.rules &&
    usermod -aG input '$(whoami)' &&
    udevadm control --reload-rules &&
    udevadm trigger --action=add --subsystem-match=input
" || echo "WARNING: udev rule install failed — PTT may not see antimicrox devices" >&2

# ── 10. INSTALL SYSTEMD SERVICES ──────────────────────────────────────────────
echo "→ Installing systemd user services..."
mkdir -p "${SERVICE_DIR}"
for svc in "${SERVICES[@]}"; do
    cp "${INSTALL_DIR}/systemd/${svc}" "${SERVICE_DIR}/"
done

systemctl --user daemon-reload
# Services are DISABLED after install so they start/stop ONLY from the AI
# Controller desktop launcher.  The launcher app has a "Start on boot"
# checkbox (it writes a .desktop autostart entry for the launcher itself),
# which is the ONLY sanctioned auto-start path.  Enabling the individual
# services directly would bypass the launcher and is not supported.
# ONE EXCEPTION (round-5 review #6): the tahuti-readme-nudge TIMER — enabled
# here on purpose (see section 10a) because it lives OUTSIDE the launcher: a
# self-offering card ("Turn off") for voice-agent onboarding, quiet while you
# are busy, and the launcher does not manage it.
for svc in "${SERVICES[@]}"; do
    systemctl --user disable "${svc}" 2>/dev/null || true
done

# ── 10a. README NUDGE TIMER (voice-agent onboarding reminder) ────────────────
# The avatar card ("Want to learn more?") fires from a user timer, not from
# the launcher-managed services: tahuti_nudge.py stays quiet while you are
# busy, and the card itself offers "Turn off", so it is safe to enable at
# install. Disable later with:
#   systemctl --user disable --now tahuti-readme-nudge.timer
if [[ -f "${INSTALL_DIR}/systemd/tahuti-readme-nudge.service" && \
      -f "${INSTALL_DIR}/systemd/tahuti-readme-nudge.timer" ]]; then
    cp "${INSTALL_DIR}/systemd/tahuti-readme-nudge.service" "${SERVICE_DIR}/"
    cp "${INSTALL_DIR}/systemd/tahuti-readme-nudge.timer" "${SERVICE_DIR}/"
    # round-4 review #4: under `set -euo pipefail` a headless run (ssh/sudo/CI,
    # no user D-Bus) aborted the WHOLE install right here. Warn, don't stop.
    systemctl --user daemon-reload 2>/dev/null || \
        echo "WARNING: systemctl daemon-reload failed (no user D-Bus?) — the nudge timer may not activate until you re-run it as your desktop user" >&2
    systemctl --user enable --now tahuti-readme-nudge.timer 2>/dev/null || \
        echo "WARNING: could not enable tahuti-readme-nudge.timer — enable it manually: systemctl --user enable --now tahuti-readme-nudge.timer" >&2
else
    echo "WARNING: README nudge templates missing — reminder card not wired." >&2
fi

# ── 11. INSTALL DESKTOP LAUNCHER (launcher app controls services) ──
echo "→ Installing desktop launcher..."
chmod +x "${INSTALL_DIR}/scripts/ai-controller-launcher.sh"
DESKTOP_DIR="${HOME}/.local/share/applications"
mkdir -p "${DESKTOP_DIR}"
cp "${INSTALL_DIR}/ai-controller-launcher.desktop" "${DESKTOP_DIR}/"
sed -i "s|__AI_CONTROLLER_DIR__|${INSTALL_DIR}|g" "${DESKTOP_DIR}/ai-controller-launcher.desktop"

# ── 12. NOTE: Services are installed but NOT auto-started — use the launcher.
echo ""
echo "→ Services installed but not started. Use the AI Controller desktop app to start them."
echo ""
echo "Driver enforcement:"
echo "  xpad is hard-blocked; xone-only is enforced at boot by xone-driver-guard.service"
echo ""
echo "Check driver status with:"
echo "  lsmod | grep -E 'xpad|xone_wired'"
echo "  systemctl status xone-driver-guard.service"
echo ""

echo ""
echo "======================================"
echo "  INSTALLATION COMPLETE"
echo "======================================"
echo ""
echo "Install directory: ${INSTALL_DIR}"
echo "Config file:       ${CONFIG_FILE}"
echo ""
echo "Check status with:"
echo "  systemctl --user status ${SERVICES[*]}"
echo ""

echo "── NEXT STEPS ──"
echo "1. Log out and back in (for input group membership to take effect)."
echo "2. Plug in your wired Xbox Series X/S controller."
echo "3. Put on headphones."
echo "4. Open the AI Controller launcher from your applications menu,"
echo "   or run: ${INSTALL_DIR}/scripts/ai-controller-launcher.sh"
echo "5. Click **Fix Controller + Start Services** (recommended first run)."
echo "6. Press **Right Trigger** and talk — text appears at your cursor."
echo "7. Press **View** button (left of Guide) for the floating keyboard."
echo "8. Press **Guide** button (center Xbox logo) for the controller legend HUD."
echo ""
echo "── VOICE & AVATAR SETUP ──"
echo "If you skipped first-run setup, or want to change voices later:"
echo "  ${INSTALL_DIR}/.venv/bin/python3 ${INSTALL_DIR}/scripts/controller_setup.py"
echo "  Or click SETUP on the floating keyboard (View button)."
echo ""
echo "Avatar roster: Tahuti (default, Kokoro/am_onyx), Seba, Kunoichi, Ogun."
echo "Each has its own portrait and voice profile (engine, voice ID, rate, pitch)."
echo ""
echo "Documentation: ${INSTALL_DIR}/README.md and ${INSTALL_DIR}/INSTALL.md"
