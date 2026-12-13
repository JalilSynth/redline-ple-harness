#!/usr/bin/env bash
# Starts a LiteLLM proxy on :4000 that serves google-cloud model names from a local OpenAI-compatible server.
set -euo pipefail
: "${MODEL_PROXY_KEY:?set MODEL_PROXY_KEY (any random string; put the same one in local.env)}"
export LOCAL_LLM_BASE="${LOCAL_LLM_BASE:-http://127.0.0.1:11434/v1}"
export LOCAL_GEMMA="${LOCAL_GEMMA:-gemma4:26b}"
export LOCAL_GPTOSS="${LOCAL_GPTOSS:-gpt-oss:120b}"
# litellm does not expand os.environ inside a model string: render the config first
cfg="$(mktemp --suffix .yaml)"
sed -e "s#openai/os.environ/LOCAL_GEMMA#openai/${LOCAL_GEMMA}#" -e "s#openai/os.environ/LOCAL_GPTOSS#openai/${LOCAL_GPTOSS}#" \
  "$(dirname "$0")/litellm-local.yaml" > "$cfg"
exec uv run --no-project --python 3.11 --with 'litellm[proxy]==1.90.0' litellm \
  --config "$cfg" --host "${MODEL_PROXY_HOST:-0.0.0.0}" --port "${MODEL_PROXY_PORT:-4000}"
