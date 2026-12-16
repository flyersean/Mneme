# Spec: Backend / Chat Isolation & Config Persistence

## 1. Definitions

- **Backend**: every model, provider, base URL, and key *except* chat — specifically embed, label, utility/title, and any other auxiliary calls.
- **Chat**: the active chat model, chat provider, chat base URL, and chat API key.

## 2. Core Invariants

1. **Strict separation**: Chat and backend never share mutable env vars or globals. Changing the chat provider, swapping the chat model, or restarting the proxy must have zero effect on backend settings or credentials.
2. **Backend locked at startup**: Backend model/provider settings are loaded once at process boot from `backend.env` and are immutable for the life of the process.
3. **No automatic writes to backend**: Nothing in the proxy runtime automatically writes `backend.env`. It is written only by:
   - proxy creation (`mneme_setup.py`),
   - manual edit by the user, or
   - an explicit user-initiated backend update command/endpoint (takes effect on restart).
4. **No silent fallback to chat**: If a backend provider, base URL, or key is missing/invalid, the backend call fails loudly (surfaces on `/health` and the chat-page indicator). It must never fall back to the chat provider or chat key.
5. **Restart preserves shutdown state**: Restarting the proxy reloads the exact chat config state that was in use at shutdown — runtime model/provider swaps are not silently lost or re-derived.
6. **Default config backup**: A clean copy of the default config (`mneme.yaml.default`) is kept alongside `mneme.yaml`. No automatic fallback loader; if `mneme.yaml` is corrupted, the user renames `mneme.yaml.default` into place.

## 3. Storage Layout

Per instance (`chunks/instances/<port>/`):

| File | Owns | Written by |
|---|---|---|
| `backend.env` | Backend model choices & providers (`EMBED_PROVIDER`, `EMBED_MODEL`, `LABEL_PROVIDER`, `LABEL_MODEL`, `UTILITY_MODEL`, etc.) | Proxy creation, manual edit, explicit user command only |
| `~/mneme/env` | Provider API keys (`OPENROUTER_API_KEY`, `DEEPSEEK_API_KEY`, `VENICE_API_KEY`, etc.) | User / setup (unchanged from current key storage) |
| `mneme.yaml` | Chat config & runtime settings (no backend model/provider keys) | User / chat config edits / swap persistence |
| `mneme.yaml.default` | Clean backup of initial default config | Proxy creation (never auto-overwritten) |

## 4. Key & Base URL Resolution (Fixing the Root Cause)

- **Eliminate `OPENROUTER_BASE_URL` / `OPENROUTER_API_KEY` carrier reuse**: `_resolve_provider()` must stop overwriting `os.environ["OPENROUTER_API_KEY"]` and `os.environ["OPENROUTER_BASE_URL"]` with the active chat vendor's credentials.
- **Separate chat runtime state**: Chat uses its own dedicated variables/struct (`CHAT_PROVIDER`, `CHAT_BASE_URL`, `CHAT_API_KEY`, `CHAT_MODEL`), resolved from `PROVIDER_CATALOG` + `~/mneme/env`.
- **Backend resolution from catalog + `backend.env`**: `_aux_conn(role)` resolves `provider` from the startup-locked `backend.env` values, looks up `base_url` and `api_key_env` directly from `PROVIDER_CATALOG[provider]`, and reads the key from `~/mneme/env` (or process env). Never reads `_AUX_OR_BASE` captured from mutable `os.environ`.
- **Swap engine scope**: `_apply_provider_runtime()` and `_revert_to_base_locked()` touch only chat state and persist the active chat selection so a restart reloads it.
- **`/providers/key` scope**: Updating a provider key writes to `~/mneme/env` (or the target provider's key entry) without mutating unrelated providers' base URLs or keys.

## 5. Startup (`start_proxy.sh`)

- Source `~/mneme/env` (API keys) and `$INST/backend.env` (locked backend settings) before starting `mneme_proxy.py`.
- Remove the `unset LABEL_MODEL LABEL_PROVIDER EMBED_PROVIDER OPENROUTER_BASE_URL` line that currently discards backend settings on restart.
- Stop sourcing the 143-line `env_safe.sh` dump for backend config.

## 6. Acceptance Criteria

1. `mneme.yaml` contains no `embed_model`, `embed_provider`, `label_model`, `label_provider`, or `utility_model` keys.
2. Booting with a non-OpenRouter chat provider (e.g. DeepSeek, Venice) while `backend.env` specifies OpenRouter for embed/label results in `embed.ok: true` and `label.ok: true` on `/health`, including across repeated self-restarts.
3. Swapping the chat model/provider at runtime does not change any backend provider, base URL, or key; restarting after a swap boots into the swapped chat model.
4. Removing or blanking `EMBED_PROVIDER` in `backend.env` causes embed to fail loudly on `/health` rather than silently sending requests to the chat provider's base URL.
5. `mneme.yaml.default` exists in the instance directory and is untouched by normal operation.
