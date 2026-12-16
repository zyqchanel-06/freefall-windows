# Privacy policy

Freefall for Windows runs locally. It has no telemetry, analytics, or crash reporting: the run log (`runs/`) is written to the local disk only.

**This program will not transfer any information to other networked systems unless specifically requested by the user or the person installing or operating it.**

When you choose to use these features, data is sent to the endpoints you configure:

- **Model providers (planner / vision / guide):** the prompt and, when enabled, screen captures and UI Automation summaries are sent to the model API endpoint you selected (OpenAI, Anthropic, Gemini, an OpenAI-compatible base URL, a local model, etc.) so it can plan or act.
- **Live voice (optional):** microphone audio, screen captures and the conversation are sent to the realtime provider you start (Gemini Live, OpenAI Realtime or a compatible endpoint).
- **Speech recognition:** by default it uses Windows offline speech recognition (`windows:zh-CN`); no audio leaves the machine. Cloud speech models, if selected, send audio to that provider.
- **ChatGPT 计划 (Codex CLI):** uses the locally installed Codex CLI and the account you logged in with; its network behavior is that of Codex CLI.

Local data: settings and logs stay on this machine; API keys are stored locally, encrypted with Windows DPAPI (`%APPDATA%\Freefall\keys.dpapi.json`). Uninstalling the app may leave this data behind; delete the Freefall data folder under `%APPDATA%` to remove it.
