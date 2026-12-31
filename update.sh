#!/bin/bash
# ./update.sh           rafraîchit les définitions et liste les mises à jour (apt, pip, DietPi)
# ./update.sh -upgrade  puis les installe, HabController arrêté pendant l'opération

REPO_DIR="$(cd "$(dirname "$0")" && pwd)"
PIP="$REPO_DIR/.venv/bin/pip"
DIETPI_UPDATE=/boot/dietpi/dietpi-update

lister() {
    sudo apt-get update -qq || echo "Échec du contrôle apt"
    apt list --upgradable 2>/dev/null | grep / | sed 's/^/apt : /'

    sortie=$(sudo "$DIETPI_UPDATE" 2 2>&1 </dev/null)
    grep -q "Got valid latest version" <<< "$sortie" || echo "$sortie"
    [ -f /run/dietpi/.update_available ] && echo "DietPi : $(cat /run/dietpi/.update_available)"
    [ -f /run/dietpi/.live_patches ] && echo "DietPi : correctifs disponibles"

    if sortie=$("$PIP" install --upgrade --dry-run -r "$REPO_DIR/requirements.txt"); then
        grep "^Would install" <<< "$sortie"
    else
        echo "Échec du contrôle pip"
    fi
}

installer() {
    trap 'sudo systemctl start habctrl' EXIT  # relancé même si une mise à jour échoue
    sudo systemctl stop habctrl

    echo "=== Installation apt ==="
    sudo apt upgrade || exit 1

    echo "=== Installation DietPi ==="
    sudo "$DIETPI_UPDATE"

    echo "=== Installation pip ==="
    "$PIP" install --upgrade -r "$REPO_DIR/requirements.txt" || exit 1
}

case "$1" in
    "")       lister ;;
    -upgrade) lister; installer ;;
    *)        echo "Usage : ./update.sh [-upgrade]"; exit 1 ;;
esac
