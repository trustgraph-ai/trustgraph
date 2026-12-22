# OpenDesign Router Provider

[OpenDesign Router](https://go.open-design.ai/?utm_source=affiliate&utm_medium=creator&utm_campaign=affiliate_evergreen&utm_content=aff_085&ref=392391c580c14b2f903def38499c04ed) (built by the [OpenDesign](https://github.com/nexu-io/open-design) open-source team, 100K+ GitHub stars) provides an OpenAI-compatible unified API gateway giving TrustGraph access to 100+ text, reasoning, and multimodal models (including Claude, GPT, Gemini, DeepSeek, Qwen, and more) with a single API key.

## Get an API Key

1. Sign up on [OpenDesign Router](https://go.open-design.ai/?utm_source=affiliate&utm_medium=creator&utm_campaign=affiliate_evergreen&utm_content=aff_085&ref=392391c580c14b2f903def38499c04ed) (TrustGraph users receive an extra Reset Card on their first payment).
2. Generate an API key in your dashboard.

## Environment Variables

```bash
export OPENDESIGN_API_KEY="your-api-key"
# Optional overrides:
export OPENDESIGN_BASE_URL="https://router.open-design.ai/v1"
export OPENDESIGN_MODEL="claude-sonnet-4-5"
```

## Running the Service

```bash
text-completion-opendesign \
  --model claude-sonnet-4-5 \
  --api-key "$OPENDESIGN_API_KEY"
```

You can switch to any model available on OpenDesign Router by passing `-m` / `--model` (for example, `gpt-5.4`, `deepseek-v4-pro`, `gemini-2.5-pro`, or `claude-opus-4-6`), and optionally pass `--variant` (`openai`, `deepseek`, `qwen`, `mistral`, `glm`) when enabling model-specific reasoning parameters via `--thinking`.
