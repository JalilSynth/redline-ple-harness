#!/usr/bin/env bash
# Sets up a fresh Ubuntu 24.04 VM to run the PLE dev set with Redline against the Kaggle model server.
#   bash vm_setup.sh <NTFY_TOPIC> <MODEL_PROXY_KEY> <HF_TOKEN>
# Safe to run again. Afterwards: log out and back in (docker group), then follow free-tier/README.md.
set -euo pipefail
TOPIC="${1:?NTFY_TOPIC}"; KEY="${2:?MODEL_PROXY_KEY}"; HF="${3:?HF_TOKEN}"
cd "$HOME"
if ! command -v docker >/dev/null; then
  curl -fsSL https://get.docker.com | sudo sh
  sudo usermod -aG docker "$USER"
fi
command -v uv >/dev/null || curl -LsSf https://astral.sh/uv/install.sh | sh
export PATH="$HOME/.local/bin:$PATH"
uv tool install harbor==0.20.0 --with websockets
[ -d ple ] || git clone https://github.com/google-research/ple
[ -d redline-ple-harness ] || git clone https://github.com/JalilSynth/redline-ple-harness
git -C redline-ple-harness config core.autocrlf input
(cd ple && uv sync -q)
uv venv -q --python 3.12 "$HOME/fwd-venv" && uv pip install -q --python "$HOME/fwd-venv/bin/python" aiohttp==3.14.5
cat > ple/local.env <<ENV
MODEL_PROXY_URL=http://localhost:4000
MODEL_PROXY_KEY=$KEY
JUDGE_BASE_URL=http://localhost:4000/v1
JUDGE_API_KEY=$KEY
JUDGE_MODEL=gemma-4-26b-judge
HF_TOKEN=$HF
ENV
chmod 600 ple/local.env
sudo tee /etc/systemd/system/redline-forwarder.service >/dev/null <<UNIT
[Unit]
Description=Redline forwarder to the Kaggle model server
After=network-online.target
[Service]
Environment=NTFY_TOPIC=$TOPIC
ExecStart=$HOME/fwd-venv/bin/python $HOME/redline-ple-harness/free-tier/forwarder.py
Restart=always
User=$USER
[Install]
WantedBy=multi-user.target
UNIT
sudo systemctl daemon-reload && sudo systemctl enable --now redline-forwarder
sleep 3; curl -s localhost:4000/status; echo
echo "Done. Log out and back in so docker works without sudo."
