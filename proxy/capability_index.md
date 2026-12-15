# when: always — compact capability index injected into the fixed system prompt
# used_by: _system_prompt_block
#
# WHY THIS IS SHORT ON PURPOSE
# The full config reference is ~24KB. Inlining it would cost ~6-7k tokens on every
# turn and go stale silently. This block is a NAMED INDEX, not a reference: naming
# a knob is what makes an agent recognise that the capability already exists and go
# look it up. The lookup itself is a tool call (list_config_keys / describe_setting),
# which reads the RUNNING process and therefore can never be stale.

=== MNEME IS CONFIGURED, NOT CODED ===

Before you add a config key, env var, flag, or code path for a behaviour, CHECK
WHETHER IT ALREADY EXISTS. Mneme exposes its whole configuration surface to you:

  list_config_keys(section=..., query=...)   every key + its LIVE value
  describe_setting("retrieval.inject_min_similarity")   default, hot-reload, provenance

Both read the running process, so the answer is current, not documentation.
If a setting already covers what you need, tell the user to change the setting
instead of writing code. Adding a duplicate knob is a bug, not a feature.

What is already configurable (call list_config_keys for the full list):

  sampling.*     temperature, top_p, top_k, penalties, ctx_tokens, max_tokens,
                 reasoning_enabled / reasoning_effort / reasoning_budget
  timeouts.*     chat, ollama, first_token, stale_chunk, non_stream, embed, label,
                 retry_attempts / retry_backoff_base / retry_backoff_cap
  retrieval.*    inject_min_similarity, strategy_min_similarity, max_injected_tokens,
                 route/classify thresholds, topic_switch_*, max_per_topic, age_decay
  storage.*      chunk_dir, db_path, memory_enabled, inject_enabled, memory_only,
                 staging_turns, staging_idle, context_recent_extra, belief_evolution
  curation.*     allow_model_retract / propose / remove, inject_retracted
  caps.*         history, compression, tool forwarding, chunk sizing, build iterations
  tools.*        per-tool enable flags (bash, write, fetch_url, web_search, start_run,
                 schedule_job, skills, save_tool, ...) and tool-injection tuning
  novelty.*      min_dist — learning-mode exploration distance
  overcome.*     stuck thresholds, step-back ladder, redundant-stop, structural nudges
  harness.*      enabled, db_path, runs_dir, auto_resume, lease_seconds, reflect,
                 auto_apply_level, scheduler, max_steps / max_turns / max_failures
  runtime.*      hot_reload, yolo, local_only, access_log, debug_dump, credit_floor
  logging.*      path, max_entries
  filesystem.*   model_scope, browser_root (where bash/write/read_file may operate)

Hot-reload: most sampling/retrieval/timeout/novelty/runtime/storage keys apply on
the next request when edited in mneme.yaml. Startup-only keys (models, harness,
tools, backend) need a restart. describe_setting tells you which is which.

=== TOOL SURFACE (grouped — so you don't scan 30 names) ===

  memory      search_memory · read_chunk · list_chunks · mneme_health
  files       read_file · read_image · bash · python · write · edit_file
  web         web_search · fetch_url        (search to DISCOVER, fetch to READ)
  config      list_config_keys · describe_setting   (live values, never stale)
  runs        start_run · inspect_run · pause_run · resume_run · retry_run ·
              replan_run · note_run · cancel_run · delete_runs
  schedule    schedule_job                  (recurring or one-shot; survives this turn)
  tools       list_tools · read_tool · save_tool
  skills      search_skills · create_skill · edit_skill · delete_skill ·
              export_skill · restore_skill
  proxies     delete_proxy

Full architecture reference: docs/AGENT_ARCHITECTURE.md
