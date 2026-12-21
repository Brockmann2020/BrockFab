#!/bin/bash
set -euo pipefail
source /etc/os-release
[[ $ID == ubuntu && $VERSION_CODENAME == noble && ${WSL_DISTRO_NAME:-} == Ubuntu-Factory ]]
if command -v docker >/dev/null || [[ -S /var/run/docker.sock ]]; then
    echo "Docker bereits vorhanden. Bitte Kontext prüfen."
    exit 1
fi
sudo -v
sudo apt-get update
sudo apt-get install -y --no-remove ca-certificates curl
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc
sudo tee /etc/apt/sources.list.d/docker.sources >/dev/null <<EOF
Types: deb
URIs: https://download.docker.com/linux/ubuntu
Suites: noble
Components: stable
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/docker.asc
EOF
sudo apt-get update
sudo apt-get install -y --no-remove docker-ce docker-ce-cli containerd.io docker-buildx-plugin
sudo systemctl start docker
sudo docker version
