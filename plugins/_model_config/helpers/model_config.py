import os
from copy import deepcopy

import models
from helpers import plugins, files, perf
from helpers import yaml as yaml_helper
from helpers.providers import get_provider_config, get_providers

PRESETS_FILE = "presets.yaml"
DEFAULT_PRESETS_FILE = "default_presets.yaml"
PROVIDER_METADATA_FILE = "provider_metadata.yaml"
PRESET_SCOPE_GLOBAL = "global"
PRESET_SCOPE_PROJECT = "project"
PRESET_SLOT_CONFIG_SECTIONS = {
    "chat": "chat_model",
    "utility": "utility_model",
    "embedding": "embedding_model",
}
MODEL_SLOT_PRESET_REPLACE_FIELDS = {"kwargs"}
IMPLICIT_PRESET_SLOT_DEFAULTS = {
    "utility": {
        "ctx_length": 128000,
        "ctx_input": 0.7,
        "rl_requests": 0,
        "rl_input": 0,
        "rl_output": 0,
        "kwargs": {},
    },
    "embedding": {
        "rl_requests": 0,
        "rl_input": 0,
        "kwargs": {},
    },
}
LOCAL_PROVIDERS = {"ollama", "lm_studio", "llama_cpp", "omlx", "vllm"}
LOCAL_EMBEDDING = {"huggingface"}
_PROVIDER_METADATA_CACHE: dict | None = None


def _get_provider_metadata_path() -> str:
    plugin_dir = plugins.find_plugin_dir("_model_config")
    return files.get_abs_path(plugin_dir, PROVIDER_METADATA_FILE) if plugin_dir else ""


def get_provider_metadata(model_type: str = "chat", provider: str = "") -> dict:
    """Get plugin-owned provider metadata that does not belong in conf/model_providers.yaml."""
    global _PROVIDER_METADATA_CACHE
    if _PROVIDER_METADATA_CACHE is None:
        path = _get_provider_metadata_path()
        if path and files.exists(path):
            data = yaml_helper.loads(files.read_file(path))
            _PROVIDER_METADATA_CACHE = data if isinstance(data, dict) else {}
        else:
            _PROVIDER_METADATA_CACHE = {}

    section = _PROVIDER_METADATA_CACHE.get(model_type, {})
    if not isinstance(section, dict):
        return {}
    meta = section.get(str(provider or "").strip().lower(), {})
    return meta if isinstance(meta, dict) else {}


def _model_type_for_label(label: str) -> str:
    return "embedding" if label == "Embedding Model" else "chat"


def provider_requires_api_key(provider: str, model_type: str = "chat") -> bool:
    provider_id = str(provider or "").strip().lower()
    if not provider_id:
        return False
    cfg = get_provider_config(model_type, provider_id) or get_provider_config("chat", provider_id) or {}
    meta = get_provider_metadata(model_type, provider_id) or get_provider_metadata("chat", provider_id)
    mode = str(meta.get("api_key_mode") or cfg.get("api_key_mode") or "required").strip().lower()
    return mode not in {"none", "optional", "oauth"}


def _get_presets_path(project_name: str | None = None) -> str:
    """Return the user-editable presets path for the requested scope."""
    if project_name:
        return plugins.determine_plugin_asset_path(
            "_model_config", project_name, "", PRESETS_FILE
        )
    return files.get_abs_path(files.USER_DIR, files.PLUGINS_DIR, "_model_config", PRESETS_FILE)


def _get_default_presets_path() -> str:
    """Return the path to the default presets file shipped with the plugin."""
    plugin_dir = plugins.find_plugin_dir("_model_config")
    return files.get_abs_path(plugin_dir, DEFAULT_PRESETS_FILE) if plugin_dir else ""


def get_config(agent=None, project_name=None, agent_profile=None):
    """Get the full model config dict for the given agent/scope."""
    return plugins.get_plugin_config(
        "_model_config",
        agent=agent,
        project_name=project_name,
        agent_profile=agent_profile,
    ) or {}


def has_project_config(project_name: str) -> bool:
    path = plugins.determine_plugin_asset_path(
        "_model_config", project_name, "", plugins.CONFIG_FILE_NAME
    )
    return files.exists(path)


def load_project_llm_data(project_name: str) -> dict:
    """Build the model-settings payload shown in Project Settings."""
    project_config_exists = has_project_config(project_name)
    config = normalize_config_for_save(get_config(project_name=project_name) or {})
    return {
        "config": config,
        "config_scope": "project" if project_config_exists else "inherited",
        "has_project_config": project_config_exists,
        "selected_preset": {
            "scope": "current",
            "project_name": project_name,
            "name": "Current config",
        },
        "presets": get_combined_presets(project_name),
        "global_presets": get_presets(),
        "project_presets": get_project_presets(project_name),
    }


def save_project_llm_settings(project_name: str, llm_data: object) -> None:
    """Persist Project Settings model data without freezing inherited globals."""
    if not isinstance(llm_data, dict):
        return

    project_config_exists = has_project_config(project_name)
    project_presets = llm_data.get("project_presets")
    presets_path = _get_presets_path(project_name)
    if isinstance(project_presets, list) and (
        project_presets or files.exists(presets_path)
    ):
        save_presets(project_presets, project_name=project_name)

    config_to_save = None
    selected_preset = llm_data.get("selected_preset")
    if isinstance(selected_preset, dict) and selected_preset.get("scope") in {
        PRESET_SCOPE_GLOBAL,
        PRESET_SCOPE_PROJECT,
    }:
        preset = resolve_preset_selection(selected_preset, project_name=project_name)
        if preset:
            base_config = get_config(project_name=project_name) or {}
            config_to_save = build_config_from_preset(preset, base_config)

    config = llm_data.get("config")
    config_scope = str(llm_data.get("config_scope") or "")
    config_is_inherited = config_scope == "inherited" and not project_config_exists
    should_save_config = (
        project_config_exists
        or config_scope == "project"
        or not config_scope
    )
    if (
        config_to_save is None
        and isinstance(config, dict)
        and should_save_config
        and not config_is_inherited
    ):
        config_to_save = normalize_config_for_save(config)

    if config_to_save is not None:
        plugins.save_plugin_config("_model_config", project_name, "", config_to_save)


def _load_presets_from_path(path: str) -> list | None:
    if files.exists(path):
        data = yaml_helper.loads(files.read_file(path))
        if isinstance(data, list):
            return data
    return None


def _strip_ui_fields(value: dict, *, strip_api_key: bool) -> dict:
    cleaned = deepcopy(value)
    for key in list(cleaned.keys()):
        if key.startswith("_"):
            cleaned.pop(key, None)
    if strip_api_key:
        cleaned.pop("api_key", None)
    return cleaned


def _preset_default_values_equal(value, default) -> bool:
    if isinstance(default, float):
        try:
            return float(value) == default
        except (TypeError, ValueError):
            return False
    return value == default


def _strip_implicit_preset_defaults(slot: str, slot_config: dict) -> dict:
    cleaned = deepcopy(slot_config)
    defaults = IMPLICIT_PRESET_SLOT_DEFAULTS.get(slot, {})
    for key, default in defaults.items():
        if key in cleaned and _preset_default_values_equal(cleaned[key], default):
            cleaned.pop(key, None)
    return cleaned


def _clean_preset_for_file(preset: dict) -> dict:
    cleaned = {
        "name": str(preset.get("name", "") or ""),
    }
    for slot in PRESET_SLOT_CONFIG_SECTIONS:
        slot_config = preset.get(slot)
        if isinstance(slot_config, dict):
            slot_clean = _strip_ui_fields(slot_config, strip_api_key=False)
            cleaned[slot] = _strip_implicit_preset_defaults(slot, slot_clean)
    return cleaned


def clean_presets_for_file(presets: list) -> list:
    """Return presets without API/UI metadata, preserving the plain YAML schema."""
    cleaned = []
    for preset in presets:
        if isinstance(preset, dict):
            cleaned.append(_clean_preset_for_file(preset))
    return cleaned


def normalize_config_for_save(config: dict) -> dict:
    """Remove UI-only fields and inline API keys before storing scoped config."""
    cleaned = deepcopy(config or {})
    for section_name in ("chat_model", "utility_model", "embedding_model"):
        section = cleaned.get(section_name)
        if isinstance(section, dict):
            cleaned[section_name] = _strip_ui_fields(section, strip_api_key=True)
    return cleaned


def get_presets(project_name: str | None = None) -> list:
    """Get global model presets list (not scoped to project/agent)."""
    if project_name:
        return get_project_presets(project_name)

    path = _get_presets_path()
    presets = _load_presets_from_path(path)
    if presets is not None:
        return presets

    # Fall back to defaults bundled with the plugin
    default_path = _get_default_presets_path()
    default_presets = _load_presets_from_path(default_path) if default_path else None
    return default_presets or []


def get_project_presets(project_name: str) -> list:
    """Get presets stored beside the project-scoped _model_config config."""
    return _load_presets_from_path(_get_presets_path(project_name)) or []


def _with_preset_metadata(preset: dict, scope: str, project_name: str = "") -> dict:
    item = deepcopy(preset)
    item["scope"] = scope
    item["project_name"] = project_name if scope == PRESET_SCOPE_PROJECT else ""
    item["name"] = str(item.get("name", "") or "")
    return item


def get_combined_presets(project_name: str | None = None) -> list:
    """Get presets with explicit API metadata for unambiguous UI/API selection."""
    presets = [
        _with_preset_metadata(preset, PRESET_SCOPE_GLOBAL)
        for preset in get_presets()
        if isinstance(preset, dict)
    ]
    if project_name:
        presets.extend(
            _with_preset_metadata(preset, PRESET_SCOPE_PROJECT, project_name)
            for preset in get_project_presets(project_name)
            if isinstance(preset, dict)
        )
    return presets


def save_presets(presets: list, project_name: str | None = None) -> None:
    """Save the presets list for the requested scope."""
    path = _get_presets_path(project_name)
    files.write_file(path, yaml_helper.dumps(clean_presets_for_file(presets)))


def reset_presets(project_name: str | None = None) -> list:
    """Delete user presets for the scope. Global reset falls back to bundled defaults."""
    path = _get_presets_path(project_name)
    if os.path.exists(path):
        os.remove(path)
    return get_project_presets(project_name) if project_name else get_presets()


def resolve_preset(
    name: str,
    *,
    scope: str = PRESET_SCOPE_GLOBAL,
    project_name: str | None = None,
) -> dict | None:
    """Resolve a preset by explicit scope so same-name presets are unambiguous."""
    if scope == PRESET_SCOPE_PROJECT:
        if not project_name:
            return None
        presets = get_project_presets(project_name)
    else:
        presets = get_presets()

    for p in presets:
        if p.get("name") == name:
            return p
    return None


def resolve_preset_selection(selection: dict | str, project_name: str | None = None) -> dict | None:
    """Resolve a UI/API preset selection payload to a preset dict."""
    if isinstance(selection, str):
        return resolve_preset(selection)
    if not isinstance(selection, dict):
        return None

    scope = str(selection.get("scope") or PRESET_SCOPE_GLOBAL)
    if scope == "current":
        return None
    name = str(selection.get("name") or "")
    selected_project = str(selection.get("project_name") or project_name or "")
    return resolve_preset(name, scope=scope, project_name=selected_project or None)


def get_preset_by_name(
    name: str,
    *,
    scope: str = PRESET_SCOPE_GLOBAL,
    project_name: str | None = None,
) -> dict | None:
    """Find a preset by name. Defaults to global presets for legacy callers."""
    return resolve_preset(name, scope=scope, project_name=project_name)


def _deep_merge_dict(base: dict, override: dict) -> dict:
    """Recursively overlay override onto base without mutating either input."""
    result = deepcopy(base) if isinstance(base, dict) else {}
    for key, value in override.items():
        if (
            isinstance(value, dict)
            and isinstance(result.get(key), dict)
        ):
            result[key] = _deep_merge_dict(result[key], value)
        else:
            result[key] = deepcopy(value)
    return result


def _replace_preset_model_slot_fields(base: dict, override: dict, result: dict) -> dict:
    """Clear or replace provider-specific fields that must not leak across presets."""
    for key in MODEL_SLOT_PRESET_REPLACE_FIELDS:
        if key in override:
            value = override.get(key)
            result[key] = deepcopy(value) if isinstance(value, dict) else {}
        elif key in base:
            result[key] = {}
    return result


def _slot_has_identity(slot_config: dict) -> bool:
    return bool(slot_config.get("provider") or slot_config.get("name"))


def _get_preset_slot_config(preset: dict, slot: str) -> dict | None:
    """Return the preset payload for a slot.

    Legacy raw overrides store the main/chat model directly at the top level,
    while named presets store it under the "chat" key.
    """
    if not isinstance(preset, dict):
        return None

    slot_config = preset.get(slot)
    if isinstance(slot_config, dict):
        return slot_config

    if slot == "chat" and not any(key in preset for key in PRESET_SLOT_CONFIG_SECTIONS):
        if _slot_has_identity(preset):
            return preset

    return None


def _should_apply_preset_slot(slot: str, slot_config: dict | None) -> bool:
    if not isinstance(slot_config, dict):
        return False

    cleaned = _strip_implicit_preset_defaults(
        slot,
        _strip_ui_fields(slot_config, strip_api_key=False),
    )
    meaningful = {
        key: value
        for key, value in cleaned.items()
        if key != "api_key"
    }
    if not meaningful:
        return False

    # Slots inherit the configured model unless the preset declares a model
    # identity for that slot. This keeps empty UI placeholders from accidentally
    # overriding context/rate-limit settings.
    return _slot_has_identity(cleaned)


def _merge_model_slot(
    slot: str,
    base_slot: dict,
    preset_slot: dict,
    *,
    strip_api_key: bool,
) -> dict:
    cleaned = _strip_implicit_preset_defaults(
        slot,
        _strip_ui_fields(preset_slot, strip_api_key=strip_api_key),
    )
    if not strip_api_key and not str(cleaned.get("api_key") or "").strip():
        cleaned.pop("api_key", None)
    base = base_slot if isinstance(base_slot, dict) else {}
    return _replace_preset_model_slot_fields(base, cleaned, _deep_merge_dict(base, cleaned))


def build_config_from_preset(
    preset: dict,
    base_config: dict,
    *,
    strip_api_key: bool = True,
    slots: tuple[str, ...] | None = None,
) -> dict:
    """Overlay preset settings onto a standalone model config.

    Presets are intentionally partial: omitted fields inherit from the current
    config, so selecting a preset does not reset tuned values such as context
    windows or rate limits. Provider-specific kwargs are replaced when present
    and cleared when omitted so stale params do not leak between providers.
    """
    config = (
        normalize_config_for_save(base_config)
        if strip_api_key
        else deepcopy(base_config or {})
    )

    for slot in slots or tuple(PRESET_SLOT_CONFIG_SECTIONS):
        section = PRESET_SLOT_CONFIG_SECTIONS.get(slot)
        if not section:
            continue
        slot_config = _get_preset_slot_config(preset, slot)
        if not _should_apply_preset_slot(slot, slot_config):
            continue
        config[section] = _merge_model_slot(
            slot,
            config.get(section, {}),
            slot_config,
            strip_api_key=strip_api_key,
        )

    return config


def _resolve_override(agent) -> dict | None:
    """Resolve the active per-chat override config dict.
    Supports both raw override dicts and preset-based overrides.
    Returns None if no override is active or if override is not allowed."""
    if not agent:
        return None
    if not is_chat_override_allowed(agent):
        return None
    override = agent.context.get_data("chat_model_override")
    if not override:
        return None

    # If this is a preset reference, resolve it
    if "preset_name" in override:
        preset = get_preset_by_name(override["preset_name"])
        if not preset:
            return None
        return preset

    return override


def _is_delegated(agent) -> bool:
    """A subordinate, or the agent of a child agent's or worker's chat, as
    opposed to the agent the user talks to."""
    if getattr(agent, "number", 0):
        return True
    data = getattr(getattr(agent, "context", None), "data", None)
    return isinstance(data, dict) and bool(data.get("_parallel_parent_context_id") or data.get("child_of"))


def profile_models(agent) -> dict[str, str]:
    """Agent profile -> model target (`job_routing.profile_models`, plus the
    older `subordinate_profiles` list, which means Utility)."""
    routing = get_config(agent).get("job_routing")
    routing = routing if isinstance(routing, dict) else {}
    mapping = {str(p): "utility" for p in routing.get("subordinate_profiles") or []}
    raw = routing.get("profile_models")
    if isinstance(raw, dict):
        mapping.update({str(k).strip(): str(v).strip() for k, v in raw.items() if str(k).strip() and str(v).strip()})
    elif isinstance(raw, str):
        for line in raw.splitlines():
            if "=" in line and not line.strip().startswith("#"):
                key, _, value = line.partition("=")
                if key.strip() and value.strip():
                    mapping[key.strip()] = value.strip()
    return mapping


def subordinate_target(agent) -> str:
    """The model target this delegated agent runs on ("" = Main as usual).
    The safety check never follows it: on a Dell-sized model it allowed a
    hostile command the Main model blocks."""
    if agent is None or not _is_delegated(agent):
        return ""
    if perf.CALLER.get().startswith("infection_check"):
        return ""
    target = profile_models(agent).get(getattr(getattr(agent, "config", None), "profile", "") or "", "")
    if target in ("", "main"):
        return ""
    if target == "utility" and is_single_model_mode(agent):
        return ""
    return target if target_slot(agent, target) is not None else ""


def subordinate_on_utility(agent) -> bool:
    """Kept for callers: True when this delegated agent runs off the Main model."""
    return bool(subordinate_target(agent))


def target_slot(agent, target: str) -> dict | None:
    """The model slot for a target: `main`, `utility` or `preset:<name>` (a
    saved preset's Main model, project presets first). None if unknown."""
    target = str(target or "").strip()
    if target == "main":
        return dict(get_chat_model_config(agent, routed=False))
    if target == "utility":
        return dict(_get_utility_model_config(agent))
    if target.startswith("preset:"):
        name = target[len("preset:"):].strip()
        project = None
        try:
            from helpers import projects

            project = projects.get_context_project_name(agent.context) if agent is not None else None
        except Exception:
            project = None
        preset = (resolve_preset(name, scope=PRESET_SCOPE_PROJECT, project_name=project) if project else None) \
            or resolve_preset(name)
        if not preset:
            return None
        built = build_config_from_preset(preset, get_config(agent), strip_api_key=False, slots=("chat",))
        slot = built.get("chat_model")
        return dict(slot) if isinstance(slot, dict) and slot.get("provider") else None
    return None


def _subordinate_slot(agent, target: str = "utility") -> dict:
    """The Main slot's settings around the target's model, so history limits
    follow the target's context."""
    slot = dict(get_chat_model_config(agent, routed=False))
    chosen = target_slot(agent, target) or {}
    for key in _MODEL_IDENTITY_FIELDS:
        if key in chosen:
            slot[key] = deepcopy(chosen[key])
    if target == "utility":
        slot["vision"] = False
    if slot.get("provider") in ("lm_studio", "llama_cpp"):
        slot["kwargs"] = {"a0_api_mode": "chat_completions", **(slot.get("kwargs") or {})}
    return slot


def build_model_for_target(agent, target: str, utility: bool = False):
    """A model object for any target; `utility` asks for an answer, not thinking."""
    slot = target_slot(agent, target)
    if slot is None:
        raise ValueError(f"Unknown model target: {target}")
    cfg = apply_sampling(slot, get_sampling(agent))
    mc = build_model_config(cfg, models.ModelType.CHAT)
    kwargs = utility_kwargs(mc.provider, mc.build_kwargs()) if utility else mc.build_kwargs()
    model = models.get_chat_model(mc.provider, mc.name, model_config=mc, **kwargs)
    model.a0_perf_role = "utility" if utility and target == "utility" else ("main" if target == "main" else "routed")
    return model


def get_chat_model_config(agent=None, routed=True) -> dict:
    """Get chat model config, with per-chat override if active. `routed=False`
    ignores `subordinate_on_utility`: the real Main model."""
    target = subordinate_target(agent) if routed else ""
    if target:
        return _subordinate_slot(agent, target)
    cfg = get_config(agent)
    override = _resolve_override(agent)
    if override:
        config = build_config_from_preset(
            override,
            cfg,
            strip_api_key=False,
            slots=("chat",),
        )
        return config.get("chat_model", {})
    return cfg.get("chat_model", {})


# Fields that define which model a slot uses; single-model mode copies these
# from the Main slot into the Utility slot.
_MODEL_IDENTITY_FIELDS = ("provider", "name", "api_base", "api_key", "kwargs", "ctx_length", "vision")


def is_single_model_mode(agent=None) -> bool:
    return bool(get_config(agent).get("single_model_mode"))


def get_utility_model_config(agent=None) -> dict:
    """Get utility model config, with per-chat override if active. In
    single-model mode the Main model is used (keeping the Utility slot's own
    context-input share and rate limits)."""
    if is_single_model_mode(agent):
        utility = dict(_get_utility_model_config(agent))
        chat = get_chat_model_config(agent)
        for key in _MODEL_IDENTITY_FIELDS:
            if key in chat:
                utility[key] = deepcopy(chat[key])
        return utility
    return _get_utility_model_config(agent)


def _get_utility_model_config(agent=None) -> dict:
    cfg = get_config(agent)
    override = _resolve_override(agent)
    if override:
        config = build_config_from_preset(
            override,
            cfg,
            strip_api_key=False,
            slots=("utility",),
        )
        return config.get("utility_model", {})
    return cfg.get("utility_model", {})


def get_embedding_model_config(agent=None) -> dict:
    """Get embedding model config."""
    cfg = get_config(agent)
    model_cfg = deepcopy(cfg.get("embedding_model", {}))
    provider = str(model_cfg.get("provider") or "").strip().lower()
    name = str(model_cfg.get("name") or "").strip().strip('"').strip("'")

    if provider:
        model_cfg["provider"] = provider
    if name:
        model_cfg["name"] = name

    if name.startswith("huggingface/sentence-transformers/"):
        model_cfg["provider"] = "huggingface"
        model_cfg["name"] = name.removeprefix("huggingface/")
    elif name.startswith("sentence-transformers/") and provider in {"", "openai", "other"}:
        model_cfg["provider"] = "huggingface"
    elif provider == "huggingface" and name == "all-MiniLM-L6-v2":
        model_cfg["name"] = "sentence-transformers/all-MiniLM-L6-v2"

    return model_cfg


def get_vision_model_config(agent=None) -> dict:
    """Get the optional vision sidecar model config.

    Unlike chat/utility, this slot has no per-chat override or preset
    resolution - it's a single, simple fallback used only when the active
    chat model itself lacks vision. Returns {} when unconfigured (blank
    name), which callers must treat as "no sidecar available".
    """
    cfg = get_config(agent)
    return dict(cfg.get("vision_model") or {})


def is_vision_model_configured(agent=None) -> bool:
    # Single-model mode has no separate sidecar: the Main model's own vision
    # setting decides.
    if is_single_model_mode(agent):
        return False
    model_cfg = get_vision_model_config(agent)
    return bool(str(model_cfg.get("provider") or "").strip()) and bool(
        str(model_cfg.get("name") or "").strip()
    )


def is_chat_override_allowed(agent=None) -> bool:
    """Check if per-chat model override is enabled."""
    cfg = get_config(agent)
    return bool(cfg.get("allow_chat_override", False))


def get_ctx_history(agent=None) -> float:
    """Get the chat model context history ratio."""
    cfg = get_chat_model_config(agent)
    return float(cfg.get("ctx_history", 0.7))


def get_ctx_output(agent=None) -> float:
    """Portion of the chat window held back for the model's own reply.

    History compression treats this as unavailable, so a model that needs
    room to reason before emitting a tool call can be given it without
    lowering ctx_history and losing conversation instead.
    """
    cfg = get_chat_model_config(agent)
    return float(cfg.get("ctx_output", 0.1))


def get_ctx_input(agent=None) -> float:
    """Get the utility model context input ratio."""
    cfg = get_utility_model_config(agent)
    return float(cfg.get("ctx_input", 0.7))


def _normalize_kwargs(kwargs: dict) -> dict:
    """Convert string values that are valid numbers to numeric types."""
    result = {}
    for key, value in kwargs.items():
        if isinstance(value, str):
            try:
                result[key] = int(value)
            except ValueError:
                try:
                    result[key] = float(value)
                except ValueError:
                    result[key] = value
        else:
            result[key] = value
    return result


def build_model_config(cfg: dict, model_type: models.ModelType) -> models.ModelConfig:
    """Build a ModelConfig from a config dict section."""
    return models.ModelConfig(
        type=model_type,
        provider=cfg.get("provider", ""),
        name=cfg.get("name", ""),
        api_key=cfg.get("api_key", ""),
        api_base=cfg.get("api_base", ""),
        ctx_length=int(cfg.get("ctx_length", 0)),
        vision=bool(cfg.get("vision", False)),
        limit_requests=int(cfg.get("rl_requests", 0)),
        limit_input=int(cfg.get("rl_input", 0)),
        limit_output=int(cfg.get("rl_output", 0)),
        kwargs=_normalize_kwargs(cfg.get("kwargs", {})),
    )


# Sampling parameters only local OpenAI-compatible servers accept; cloud APIs
# may reject unknown parameters, so they get temperature and top_p only.
LOCAL_SAMPLING_PROVIDERS = {"llama_cpp", "lm_studio", "ollama", "vllm"}
SAMPLING_KEYS = ("temperature", "top_p", "top_k", "repeat_penalty")


def get_sampling(agent=None) -> dict:
    sampling = get_config(agent).get("sampling")
    return sampling if isinstance(sampling, dict) else {}


def sampling_kwargs(values: dict, provider: str) -> dict:
    """LiteLLM kwargs for these sampling values (None = provider default)."""
    out: dict = {}
    local = str(provider or "").strip().lower() in LOCAL_SAMPLING_PROVIDERS
    for key in SAMPLING_KEYS:
        value = values.get(key)
        if value in (None, ""):
            continue
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if key in ("temperature", "top_p"):
            out[key] = number
        elif local:
            out.setdefault("extra_body", {})[key] = int(number) if key == "top_k" else number
    return out


def apply_sampling(cfg: dict, sampling: dict) -> dict:
    """The slot config with sampling merged into its kwargs; the slot's own
    kwargs win (a value set on the model is more specific than the preset)."""
    extra = sampling_kwargs(sampling or {}, cfg.get("provider", ""))
    if not extra:
        return cfg
    merged = dict(cfg)
    kwargs = dict(cfg.get("kwargs") or {})
    body = dict(extra.pop("extra_body", {}))
    for key, value in extra.items():
        kwargs.setdefault(key, value)
    if body:
        existing = kwargs.get("extra_body") if isinstance(kwargs.get("extra_body"), dict) else {}
        kwargs["extra_body"] = {**body, **existing}
    merged["kwargs"] = kwargs
    return merged


def build_chat_model(agent=None, routed=True):
    """Build and return a LiteLLMChatWrapper from config. `routed=False` is
    the real Main model even for a subordinate on the Utility model."""
    slot = get_chat_model_config(agent) if routed else get_chat_model_config(agent, routed=False)
    cfg = apply_sampling(slot, get_sampling(agent))
    mc = build_model_config(cfg, models.ModelType.CHAT)
    model = models.get_chat_model(
        mc.provider, mc.name, model_config=mc, **mc.build_kwargs()
    )
    # helpers/perf.py: which slot a call came from
    model.a0_perf_role = "subordinate" if routed and subordinate_on_utility(agent) else "main"
    return model


def build_main_for_utility(agent=None):
    """The real Main model doing a Utility job: an answer, not thinking."""
    cfg = apply_sampling(get_chat_model_config(agent, routed=False), get_sampling(agent))
    mc = build_model_config(cfg, models.ModelType.CHAT)
    model = models.get_chat_model(
        mc.provider, mc.name, model_config=mc, **utility_kwargs(mc.provider, mc.build_kwargs())
    )
    model.a0_perf_role = "main"
    return model


def build_utility_model(agent=None):
    """Build and return a LiteLLMChatWrapper for utility tasks."""
    cfg = apply_sampling(get_utility_model_config(agent), get_sampling(agent))
    mc = build_model_config(cfg, models.ModelType.CHAT)
    model = models.get_chat_model(
        mc.provider, mc.name, model_config=mc, **utility_kwargs(mc.provider, mc.build_kwargs())
    )
    model.a0_perf_role = "utility"
    return model


def utility_kwargs(provider: str, kwargs: dict) -> dict:
    """Utility calls (memorizing, titles, summaries) need an answer, not hidden
    thinking. A reasoning model on LM Studio otherwise thinks for minutes over
    a long history and trips the 180 s utility timeout. LM Studio honours
    `reasoning_effort: none` only on its chat-completions route, passed as
    extra_body; values the user set in the slot's kwargs win."""
    kwargs = dict(kwargs)
    if provider == "lm_studio":
        kwargs.setdefault("a0_api_mode", "chat_completions")
        extra_body = dict(kwargs.get("extra_body") or {})
        extra_body.setdefault("reasoning_effort", "none")
        kwargs["extra_body"] = extra_body
    elif provider == "llama_cpp":
        # llama-server (with --jinja) passes chat_template_kwargs to the
        # model's template; Qwen-style templates skip the thinking block.
        kwargs.setdefault("a0_api_mode", "chat_completions")
        extra_body = dict(kwargs.get("extra_body") or {})
        template_kwargs = dict(extra_body.get("chat_template_kwargs") or {})
        template_kwargs.setdefault("enable_thinking", False)
        extra_body["chat_template_kwargs"] = template_kwargs
        kwargs["extra_body"] = extra_body
    return kwargs


def build_vision_model(agent=None):
    """Build and return a LiteLLMChatWrapper for the vision sidecar.

    Caller must check is_vision_model_configured() first - this builds
    whatever is in the vision_model slot even if it's blank, same as the
    other build_* helpers.
    """
    cfg = get_vision_model_config(agent)
    mc = build_model_config(cfg, models.ModelType.CHAT)
    # Reading an image needs no hidden thinking: it multiplies the time (31 s
    # against 4 s measured) and runs a page transcription past its timeout.
    model = models.get_chat_model(
        mc.provider, mc.name, model_config=mc, **utility_kwargs(mc.provider, mc.build_kwargs())
    )
    model.a0_perf_role = "vision"
    return model


def build_embedding_model(agent=None):
    """Build and return an embedding model wrapper."""
    cfg = get_embedding_model_config(agent)
    mc = build_model_config(cfg, models.ModelType.EMBEDDING)
    return models.get_embedding_model(
        mc.provider, mc.name, model_config=mc, **mc.build_kwargs()
    )


def get_embedding_model_config_object(agent=None) -> models.ModelConfig:
    """Get a ModelConfig object for embeddings (needed by memory plugin)."""
    cfg = get_embedding_model_config(agent)
    return build_model_config(cfg, models.ModelType.EMBEDDING)


def get_chat_providers():
    """Get list of chat providers for UI dropdowns."""
    return get_providers("chat")


def get_embedding_providers():
    """Get list of embedding providers for UI dropdowns."""
    return get_providers("embedding")


def has_provider_api_key(provider: str, configured_api_key: str = "", model_type: str = "chat") -> bool:
    if not provider_requires_api_key(provider, model_type):
        return True
    configured_value = (configured_api_key or "").strip()
    if configured_value and configured_value != "None":
        return True

    api_key = models.get_api_key(provider.lower())
    return bool(api_key and api_key.strip() and api_key != "None")


def get_missing_api_key_providers(agent=None) -> list[dict]:
    """Check which configured providers are missing API keys."""
    cfg = get_config(agent)
    missing = []

    checks = [
        ("Chat Model", cfg.get("chat_model", {})),
        ("Utility Model", cfg.get("utility_model", {})),
        ("Embedding Model", get_embedding_model_config(agent)),
    ]

    for label, model_cfg in checks:
        provider = model_cfg.get("provider", "")
        if not provider:
            continue
        provider_lower = provider.lower()
        if provider_lower in LOCAL_PROVIDERS:
            continue
        if label == "Embedding Model" and provider_lower in LOCAL_EMBEDDING:
            continue

        if not has_provider_api_key(provider_lower, model_cfg.get("api_key", ""), _model_type_for_label(label)):
            missing.append({"model_type": label, "provider": provider})

    return missing


def is_chat_model_configured(config: dict | None = None) -> bool:
    cfg = config if isinstance(config, dict) else get_config()
    chat_cfg = cfg.get("chat_model", {}) if isinstance(cfg, dict) else {}
    provider = str(chat_cfg.get("provider") or "").strip()
    name = str(chat_cfg.get("name") or "").strip()
    if not provider or not name:
        return False
    return has_provider_api_key(provider.lower(), chat_cfg.get("api_key", ""), "chat")
