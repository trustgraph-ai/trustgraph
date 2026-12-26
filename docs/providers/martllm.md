# MartLLM Provider

[MartLLM](https://martllm.com/?ref=agent:trustgraph) is an OpenAI-compatible API that gives TrustGraph access to open and hosted text models (DeepSeek, Qwen, GLM, Kimi, Gemini and more) with a single API key. The same key also covers MartLLM's image, video, music and speech models, which TrustGraph does not use.

## Get an API Key

1. Sign up at [martllm.com](https://martllm.com/signup?ref=agent:trustgraph&next=/dashboard/keys); the link opens the API keys page once you are signed in.
2. Create a key on the keys page and add credit to your balance.

## Environment Variables

```bash
export MARTLLM_API_KEY="your-api-key"
# Optional overrides:
export MARTLLM_BASE_URL="https://api.martllm.com/v1"
export MARTLLM_MODEL="deepseek/deepseek-v4-pro"
```

## Running the Service

```bash
text-completion-martllm \
  --model deepseek/deepseek-v4-pro \
  --api-key "$MARTLLM_API_KEY"
```

Model IDs use the `maker/model` form. `GET https://api.martllm.com/v1/models` lists the available chat models and needs no key, so you can pick one before signing up. Switch with `-m` / `--model` (for example `qwen/qwen3.6-plus`, `z-ai/glm-5.4` or `moonshotai/kimi-k3.1-pro`). The default `--variant openai` sends `max_completion_tokens` and, with `--thinking`, `reasoning_effort`, which MartLLM's API accepts.
