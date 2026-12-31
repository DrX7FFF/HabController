#!/bin/bash
# ./update.sh           rafraîchit les définitions et liste les mises à jour (apt, pip, DietPi)
# ./update.sh -upgrade  puis les installe, HabController arrêté pendant l'opération

REPO_DIR="$(cd "$(dirname "$0")" && pwd)"
PIP="$REPO_DIR/.venv/bin/pip"
DIETPI_UPDATE=/boot/dietpi/dietpi-update

lister() {
    echo "=== apt ==="
    sudo apt update && apt list --upgradable

    echo "=== pip ==="
    if sortie=$("$PIP" install --upgrade --dry-run -r "$REPO_DIR/requirements.txt"); then
        grep "^Would install" <<< "$sortie" || echo "À jour"
    else
        echo "Échec du contrôle pip"
    fi

    echo "=== DietPi ==="
    sudo "$DIETPI_UPDATE" 2
}

installer() {
    trap 'sudo systemctl start habctrl' EXIT  # relancé même si une mise à jour échoue
    sudo systemctl stop habctrl

    echo "=== Installation apt ==="
    sudo apt upgrade || exit 1

    echo "=== Installation pip ==="
    "$PIP" install --upgrade -r "$REPO_DIR/requirements.txt" || exit 1

    echo "=== Installation DietPi ==="
    sudo "$DIETPI_UPDATE"
}

case "$1" in
    "")       lister ;;
    -upgrade) lister; installer ;;
    *)        echo "Usage : ./update.sh [-upgrade]"; exit 1 ;;
esac
