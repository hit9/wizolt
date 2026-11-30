"""provider compatibility (split from tests/test_core_logic.py)."""
import pytest
from catalog_harness import reasoning_choices, resolve
from test_core_logic import session

from wizolt.config import (
    ModelOverride,
    ProviderConfig,
)
from wizolt.model import ModelClient
from wizolt.providers.compat import bundled_policy


@pytest.mark.parametrize("model", ("o3", "o4-mini", "gpt-5.6", "gpt-6-astra"))
def test_openai_compatibility_recognizes_reasoning_model_families(model):
    provider = ProviderConfig(url="https://api.openai.com/v1", model=model)
    assert resolve(provider).chat_reasoning == "reasoning_effort"

def test_openai_compatibility_leaves_non_reasoning_chat_models_off():
    provider = ProviderConfig(url="https://api.openai.com/v1", model="gpt-4o")
    assert resolve(provider).chat_reasoning == "off"


def test_resolve_reuses_the_result_until_an_input_changes():
    policy = bundled_policy()
    provider = ProviderConfig(url="https://api.openai.com/v1", model="gpt-5", reasoning="max")
    first = policy.resolve(provider)
    assert policy.resolve(provider) is first  # unchanged inputs: the cached resolution
    provider.model = "gpt-4o"
    assert policy.resolve(provider).chat_reasoning == "off"
    provider.model = "gpt-5"
    assert policy.resolve(provider) is not first
    assert policy.resolve(provider).reasoning_effort == first.reasoning_effort
    provider.reasoning = "minimal"
    assert policy.resolve(provider).reasoning_effort == "minimal"
    provider.api = "chat"
    assert policy.resolve(provider).api == "chat"


def test_resolve_follows_declared_model_levels():
    policy = bundled_policy()
    provider = ProviderConfig(url="https://api.example.com/v1", model="custom-1", reasoning="high")
    assert policy.resolve(provider).reasoning_effort == "high"  # unknown model: unconstrained
    provider.model_overrides = (ModelOverride(match="custom-*", reasoning_levels=("low",)),)
    assert policy.resolve(provider).reasoning_effort == "low"

def test_openai_compatibility_limits_responses_reasoning_to_reasoning_models():
    reasoning = ProviderConfig(url="https://api.openai.com/v1", model="gpt-5", api="responses")
    non_reasoning = ProviderConfig(url="https://api.openai.com/v1", model="gpt-4.1", api="responses")

    assert resolve(reasoning).responses_reasoning is True
    assert resolve(non_reasoning).responses_reasoning is False

@pytest.mark.parametrize(
    ("url", "model", "reasoning", "expected"),
    (
        ("https://api.openai.com/v1", "gpt-5.6-sol", "max", "max"),
        ("https://api.openai.com/v1", "gpt-5.6-terra", "minimal", "low"),
        ("https://api.openai.com/v1", "gpt-6-astra", "minimal", "low"),
        ("https://api.openai.com/v1", "gpt-6-astra", "max", "max"),
        ("https://api.openai.com/v1", "gpt-5.5", "minimal", "low"),
        ("https://api.openai.com/v1", "gpt-5.5", "max", "xhigh"),
        ("https://api.openai.com/v1", "gpt-5.5-pro", "low", "medium"),
        ("https://api.openai.com/v1", "gpt-5.4-pro", "max", "xhigh"),
        ("https://api.openai.com/v1", "gpt-5.2-pro", "minimal", "medium"),
        ("https://api.openai.com/v1", "gpt-5.3-codex", "max", "xhigh"),
        ("https://api.openai.com/v1", "gpt-5.2-codex", "minimal", "low"),
        ("https://api.openai.com/v1", "gpt-5.4-mini", "max", "xhigh"),
        ("https://api.openai.com/v1", "gpt-5.2", "minimal", "low"),
        ("https://api.openai.com/v1", "gpt-5.1", "xhigh", "high"),
        ("https://api.openai.com/v1", "gpt-5-pro", "minimal", "high"),
        ("https://api.openai.com/v1", "gpt-5", "max", "high"),
        ("https://api.openai.com/v1", "o3", "minimal", "low"),
        ("https://api.openai.com/v1", "o4-mini", "max", "high"),
        ("https://opencode.ai/zen/v1", "gpt-5.5", "max", "xhigh"),
        # Unknown future models stay on the generic pass-through path.
        ("https://api.openai.com/v1", "gpt-5.7", "max", "max"),
    ),
)
def test_openai_effort_uses_each_models_nearest_supported_level(url, model, reasoning, expected):
    provider = ProviderConfig(url=url, model=model, api="responses", reasoning=reasoning)

    assert resolve(provider).reasoning_effort == expected

@pytest.mark.parametrize(
    ("model", "expected"),
    (("gpt-5.6-sol", "none"), ("gpt-5.5-pro", "medium"), ("gpt-5.3-codex", "low"), ("gpt-6-astra", "low"), ("gpt-6.2-sol", "low"), ("gpt-6.1-terra", "none")),
)
def test_openai_reasoning_off_uses_the_models_lowest_supported_level(model, expected):
    provider = ProviderConfig(url="https://api.openai.com/v1", model=model, api="responses", reasoning="off")

    assert resolve(provider).reasoning_effort == expected

def test_openai_gpt5_and_gpt6_families_default_to_responses():
    """OpenAI documents gpt-5.x and gpt-6 tool calling and reasoning on the Responses API, so
    api=auto routes them there; explicit config and endpoint suffixes still win."""
    for model in ("gpt-5.6-sol", "gpt-5-mini", "gpt-6-astra"):
        assert resolve(ProviderConfig(url="https://api.openai.com/v1", model=model)).api == "responses"
    assert resolve(ProviderConfig(url="https://api.openai.com/v1", model="gpt-6-astra", api="chat")).api == "chat"
    assert resolve(ProviderConfig(url="https://api.openai.com/v1/chat/completions", model="gpt-6-astra")).api == "chat"
    # Sibling families without a documented Responses contract are untouched.
    assert resolve(ProviderConfig(url="https://api.openai.com/v1", model="gpt-4.1")).api == "chat"
    assert resolve(ProviderConfig(url="https://api.openai.com/v1", model="o3")).api == "chat"


def test_gpt6_reasoning_is_mandatory_across_low_to_max():
    provider = ProviderConfig(url="https://api.openai.com/v1", model="gpt-6-astra")
    resolved = resolve(provider)
    assert resolved.reasoning_mandatory is True
    assert resolved.suppress_temperature is True
    assert reasoning_choices(provider) == ("low", "medium", "high", "xhigh", "max")
    # No none/minimal on GPT-6: off and minimal both land on the lowest real level.
    for reasoning, expected in (("off", "low"), ("minimal", "low"), ("max", "max")):
        provider.reasoning = reasoning
        assert resolve(provider).reasoning_effort == expected


def test_opencode_routes_grok_through_responses_and_uses_its_documented_levels():
    """Routing is OpenCode's; the effort scale is Grok's, and it reaches OpenCode without OpenCode
    having to say anything about Grok."""
    provider = ProviderConfig(url="https://opencode.ai/zen/v1", model="grok-4.5", reasoning="high")

    resolved = resolve(provider)

    assert resolved.api == "responses"
    assert resolved.reasoning_effort == "high"
    assert reasoning_choices(provider) == ("low", "medium", "high")

def test_opencode_routes_qwen_max_through_chat_and_the_rest_through_messages():
    """Zen moved qwen3.8-max to Chat Completions while the other Qwen models stay on Messages."""
    assert resolve(ProviderConfig(url="https://opencode.ai/zen/v1", model="qwen3.8-max")).api == "chat"
    assert resolve(ProviderConfig(url="https://opencode.ai/zen/v1", model="qwen3.8-flash")).api == "anthropic"
    assert resolve(ProviderConfig(url="https://opencode.ai/zen/v1", model="qwen3.7-plus")).api == "anthropic"


GO = "https://opencode.ai/zen/go/v1"


@pytest.mark.parametrize("url", ("https://opencode.ai/zen/v1", "https://opencode.ai/zen/gopher/v1"))
def test_opencode_go_facts_stay_off_zen(url):
    """Go and Zen share a domain but not a model table: only the /zen/go path is Go."""
    assert resolve(ProviderConfig(url=url, model="minimax-m2.7")).api == "chat"
    assert resolve(ProviderConfig(url=url, model="glm-5.3-flash", reasoning="high")).chat_reasoning == "thinking_effort"


def test_opencode_go_follows_its_documented_wires():
    """Go answers minimax-m2.7 on Chat with ModelProtocolUnsupported, and has withdrawn Chat for
    Qwen models before, so every wire is the one Go documents."""
    for model, api in (("minimax-m2.7", "anthropic"), ("minimax-m3", "anthropic"), ("qwen3.8-max", "anthropic"), ("qwen3.8-flash", "anthropic"), ("gpt-6-luna", "responses"), ("glm-5.3", "chat")):
        assert resolve(ProviderConfig(url=GO, model=model)).api == api, model
    assert resolve(ProviderConfig(url="https://opencode.ai/zen/v1", model="minimax-m3")).api == "chat"


def test_opencode_go_minimax_thinking_follows_minimaxs_messages_contract(tmp_path):
    """M3 on Messages thinks only when asked for adaptive and ignores effort; M2.x always thinks."""
    client = ModelClient(session(tmp_path))
    assert reasoning_choices(ProviderConfig(url=GO, model="minimax-m3")) == ("off", "high")
    params = {}
    client.apply_provider_params(params, ProviderConfig(url=GO, model="minimax-m3", reasoning="high"))
    assert params["thinking"] == {"type": "adaptive"}
    params = {}
    client.apply_provider_params(params, ProviderConfig(url=GO, model="minimax-m3", reasoning="off"))
    assert params == {"thinking": {"type": "disabled"}}

    assert reasoning_choices(ProviderConfig(url=GO, model="minimax-m2.7")) == ("high",)
    params = {}
    client.apply_provider_params(params, ProviderConfig(url=GO, model="minimax-m2.7", reasoning="high"))
    assert params == {}


@pytest.mark.parametrize(("model", "text_only"), (("minimax-m2.7", True), ("minimax-m3", False), ("mimo-v2.5-pro", True), ("mimo-v2.5", False), ("mimo-v2.6-pro", False)))
def test_text_only_models_are_known_before_an_image_fails(model, text_only):
    assert resolve(ProviderConfig(url=GO, model=model)).text_only is text_only
    assert resolve(ProviderConfig(url="https://openrouter.ai/api/v1", model=model)).text_only is text_only


@pytest.mark.parametrize(("model", "levels"), (("glm-5.3", ("low", "high", "max")), ("glm-5.3-flash", ("low", "high", "max")), ("glm-5.2", ("high", "max"))))
def test_opencode_go_glm_takes_reasoning_effort_alone_and_never_stops_thinking(model, levels, tmp_path):
    """Go's glm-5.3-flash upstream rejects a `thinking` field, and its GLM models refuse to stop
    thinking, so off is not offered and an off carried over still sends a level."""
    client = ModelClient(session(tmp_path))
    assert reasoning_choices(ProviderConfig(url=GO, model=model)) == levels
    for reasoning in (*levels, "off"):
        params = {}
        client.apply_provider_params(params, ProviderConfig(url=GO, model=model, reasoning=reasoning))
        assert params == {"reasoning_effort": reasoning if reasoning != "off" else levels[0]}


@pytest.mark.parametrize("url", ("https://api.deepseek.com", GO))
def test_deepseek_v41_flash_alias_takes_deepseek_thinking_controls(url, tmp_path):
    client = ModelClient(session(tmp_path))
    params = {}
    client.apply_provider_params(params, ProviderConfig(url=url, model="deepseek-v4.1-flash", reasoning="max"))
    assert params == {"extra_body": {"thinking": {"type": "enabled"}}, "reasoning_effort": "max"}
    params = {}
    client.apply_provider_params(params, ProviderConfig(url=url, model="deepseek-v4.1-flash", reasoning="off"))
    assert params == {"extra_body": {"thinking": {"type": "disabled"}}}


def test_opencode_routes_muse_spark_through_responses():
    provider = ProviderConfig(url="https://opencode.ai/zen/v1", model="muse-spark-1.3")

    assert resolve(provider).api == "responses"


@pytest.mark.parametrize("url", ("https://api.commandcode.ai/provider/v1", "https://commandcode.ai/provider/v1"))
def test_commandcode_routes_claude_through_messages_and_others_through_chat(url):
    """One base URL multiplexes protocols by model: Claude only answers on /v1/messages, and
    OpenAI/open models answer on the generic chat default, so no rule exists for them."""
    assert resolve(ProviderConfig(url=url, model="claude-sonnet-4-6")).api == "anthropic"
    assert resolve(ProviderConfig(url=url, model="deepseek/deepseek-v4-flash")).api == "chat"


def test_commandcode_sends_no_prompt_cache_key():
    """Command Code documents no cache-key parameter, so the routing hint stays off."""
    provider = ProviderConfig(url="https://api.commandcode.ai/provider/v1", model="gpt-6-sol")

    assert resolve(provider).prompt_cache_key is False


@pytest.mark.parametrize(
    ("model", "reasoning", "chat_reasoning", "effort"),
    (
        ("deepseek-v4-flash", "medium", "thinking", "high"),
        ("glm-5.2", "xhigh", "thinking_effort", "max"),
        ("kimi-k3", "medium", "reasoning_effort", "high"),
    ),
)
def test_opencode_reuses_model_family_reasoning_capabilities(model, reasoning, chat_reasoning, effort):
    provider = ProviderConfig(url="https://opencode.ai/zen/v1", model=model, reasoning=reasoning)

    resolved = resolve(provider)

    assert resolved.chat_reasoning == chat_reasoning
    assert resolved.reasoning_effort == effort

@pytest.mark.parametrize("url", ("https://api.deepseek.com", "https://opencode.ai/zen/v1"))
@pytest.mark.parametrize(("reasoning", "expected"), (("minimal", "low"), ("medium", "high"), ("high", "high"), ("max", "max")))
def test_deepseek_effort_is_resolved_before_request_construction(url, reasoning, expected, tmp_path):
    provider = ProviderConfig(url=url, model="deepseek-v4-flash", reasoning=reasoning)

    assert resolve(provider).reasoning_effort == expected

    params = {}
    ModelClient(session(tmp_path)).apply_provider_params(params, provider)
    assert params == {"reasoning_effort": expected, "extra_body": {"thinking": {"type": "enabled"}}}

def test_unknown_provider_can_explicitly_pass_through_max_effort(tmp_path):
    client = ModelClient(session(tmp_path))
    provider = ProviderConfig(url="https://models.example/v1", model="future-reasoner", reasoning="max", chat_reasoning="reasoning_effort")
    params = {}

    client.apply_provider_params(params, provider)

    assert params == {"reasoning_effort": "max"}

def test_qwen_token_plan_compatibility_uses_reasoning_effort(tmp_path):
    client = ModelClient(session(tmp_path))
    provider = ProviderConfig.from_dict(
        {
            "url": "https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1",
            "model": "qwen3.8-max-preview",
            "reasoning": "medium",
        }
    )
    assert resolve(provider).chat_reasoning == "reasoning_effort"
    assert resolve(provider).reasoning_history == "current_turn"

    # Qwen3.8-Max documents low/medium/xhigh; the two levels it has no spelling for fold to the
    # nearest one it does, which for both is xhigh.
    for reasoning, expected in (
        ("minimal", "low"),
        ("low", "low"),
        ("medium", "medium"),
        ("high", "xhigh"),
        ("xhigh", "xhigh"),
        ("max", "xhigh"),
    ):
        provider.reasoning = reasoning
        params = {}
        client.apply_provider_params(params, provider)
        assert params == {"reasoning_effort": expected}

    provider.reasoning = "off"
    params = {}
    client.apply_provider_params(params, provider)
    assert params == {"reasoning_effort": "none"}

    provider.url = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    assert resolve(provider).chat_reasoning == "reasoning_effort"

    # A lookalike domain is not the endpoint — but the model is still the model, and how it takes
    # reasoning is a fact about it, so the format follows the model name rather than the domain.
    provider.url = "https://notaliyuncs.com/compatible-mode/v1"
    assert resolve(provider).chat_reasoning == "reasoning_effort"
    assert resolve(provider).reasoning_history == "all"

    provider.model = "other-model"
    assert resolve(provider).chat_reasoning == "off"

def test_kimi_compatibility_uses_model_native_reasoning_controls(tmp_path):
    client = ModelClient(session(tmp_path))
    provider = ProviderConfig(url="https://api.moonshot.ai/v1", model="kimi-k3", reasoning="medium", temperature=0.2)
    resolved = resolve(provider)
    assert resolved.chat_reasoning == "reasoning_effort"
    assert resolved.prompt_cache_key is True
    assert resolved.reasoning_history == "all"
    assert client.prompt_cache_key(provider, None).startswith("wizolt-")

    params = {}
    client.apply_provider_params(params, provider)
    assert params == {"reasoning_effort": "high"}

    provider.reasoning = "max"
    params = {}
    client.apply_provider_params(params, provider)
    assert params == {"reasoning_effort": "max"}

    provider.reasoning = "off"
    params = {}
    client.apply_provider_params(params, provider)
    assert params == {"reasoning_effort": "low"}

    provider.model = "kimi-k2.6"
    assert resolve(provider).reasoning_history == "current_turn"
    params = {}
    client.apply_provider_params(params, provider)
    assert params == {"extra_body": {"thinking": {"type": "disabled"}}}

    provider.reasoning = "low"
    params = {}
    client.apply_provider_params(params, provider)
    assert params == {"extra_body": {"thinking": {"type": "enabled"}}}

    provider.model = "kimi-k2.7-code-highspeed"
    params = {}
    client.apply_provider_params(params, provider)
    assert params == {}

    provider.url = "https://api.moonshot.cn/v1"
    assert resolve(provider).chat_reasoning == "mandatory_thinking"

def test_kimi_code_compatibility_is_distinct_from_open_platform(tmp_path):
    client = ModelClient(session(tmp_path))
    provider = ProviderConfig(url="https://api.kimi.com/coding/v1", model="k3", reasoning="medium", temperature=0.2)
    resolved = resolve(provider)
    assert resolved.chat_reasoning == "reasoning_effort"
    assert resolved.prompt_cache_key is True
    assert resolved.reasoning_history == "all"
    assert client.prompt_cache_key(provider, None).startswith("wizolt-")

    params = {}
    client.apply_provider_params(params, provider)
    assert params == {"temperature": 0.2, "reasoning_effort": "high"}

    provider.reasoning = "off"
    params = {}
    client.apply_provider_params(params, provider)
    assert params == {"temperature": 0.2, "reasoning_effort": "none"}

    provider.model = "kimi-for-coding-highspeed"
    provider.reasoning = "high"
    params = {}
    client.apply_provider_params(params, provider)
    assert resolve(provider).chat_reasoning == "mandatory_thinking"
    assert params == {"temperature": 0.2}

@pytest.mark.parametrize("url", ("https://api.z.ai/api/paas/v4", "https://open.bigmodel.cn/api/paas/v4"))
# GLM-5.2 documents high and max only, and resolves anything that is not "high" to max. Sending an
# unfolded level would buy the most expensive setting for a request that asked for the cheapest, so
# everything at or below high folds to high — its low end — and the rest folds up to max.
@pytest.mark.parametrize(
    ("reasoning", "expected"),
    (("minimal", "high"), ("low", "high"), ("medium", "high"), ("high", "high"), ("xhigh", "max"), ("max", "max")),
)
def test_zai_regional_endpoints_share_documented_reasoning_effort(url, reasoning, expected, tmp_path):
    client = ModelClient(session(tmp_path))
    provider = ProviderConfig(url=url, model="glm-5.2", reasoning=reasoning, temperature=0.6)
    resolved = resolve(provider)
    assert resolved.chat_reasoning == "thinking_effort"
    assert resolved.prompt_cache_key is False
    assert resolved.reasoning_history == "current_turn"
    assert client.prompt_cache_key(provider, None) == ""

    params = {}
    client.apply_provider_params(params, provider)
    assert params == {
        "temperature": 0.6,
        "reasoning_effort": expected,
        "extra_body": {"thinking": {"type": "enabled"}},
    }

    provider.reasoning = "off"
    params = {}
    client.apply_provider_params(params, provider)
    assert params == {"temperature": 0.6, "extra_body": {"thinking": {"type": "disabled"}}}

@pytest.mark.parametrize("url", ("https://api.z.ai/api/paas/v4", "https://open.bigmodel.cn/api/paas/v4"))
def test_zai_older_reasoning_families_use_only_thinking_toggle(url, tmp_path):
    client = ModelClient(session(tmp_path))
    provider = ProviderConfig(url=url, model="glm-5.1", reasoning="high", temperature=0.6)
    assert resolve(provider).chat_reasoning == "thinking_toggle"

    params = {}
    client.apply_provider_params(params, provider)
    assert params == {"temperature": 0.6, "extra_body": {"thinking": {"type": "enabled"}}}

ARK = "https://ark.cn-beijing.volces.com/api/v3"


def test_ark_sends_its_thinking_contract_on_every_wire(tmp_path):
    """Ark leaves thinking on for the models it labels reasoning models, so an unsent toggle is not
    off. Each of its three endpoints spells the toggle and the depth differently, and only Responses
    has to be asked for the sealed reasoning it otherwise withholds."""
    client = ModelClient(session(tmp_path))
    provider = ProviderConfig(url=ARK, model="doubao-seed-evolving", reasoning="high")
    assert resolve(provider).chat_reasoning == "ark_thinking"

    params = {}
    client.apply_provider_params(params, provider)
    assert params == {"reasoning_effort": "high", "extra_body": {"thinking": {"type": "enabled"}}}

    provider.reasoning = "off"
    params = {}
    client.apply_provider_params(params, provider)
    assert params == {"extra_body": {"thinking": {"type": "disabled"}}}

    responses = ProviderConfig(url=f"{ARK}/responses", model="doubao-seed-evolving", reasoning="high")
    params = {}
    client.apply_provider_params(params, responses)
    assert params == {"reasoning": {"effort": "high"}, "include": ["reasoning.encrypted_content"]}

    responses.reasoning = "off"
    params = {}
    client.apply_provider_params(params, responses)
    assert params == {"reasoning": {"effort": "minimal"}}

    messages = ProviderConfig(url=f"{ARK}/compatible/v1/messages", model="doubao-seed-evolving", reasoning="high")
    params = {}
    client.apply_provider_params(params, messages)
    assert params == {"thinking": {"type": "enabled"}, "output_config": {"effort": "high"}}


@pytest.mark.parametrize(
    ("model", "levels"),
    (
        # Ark takes all five depths from every model that accepts the field, and documents which of
        # them it folds together per model. Only the ones that still differ are worth offering.
        ("doubao-seed-evolving", ("low", "medium", "high")),
        ("doubao-seed-2-0-lite-260428", ("low", "medium", "high")),
        ("deepseek-v4-flash-260425", ("high", "max")),
        ("glm-5-2-260617", ("high", "max")),
        ("deepseek-v4-flash-ga-260731", ("low", "high", "max")),
        ("glm-5-3-flash-260828", ("low", "high", "max")),
        # A version-less family id is served from the family's current snapshot, which is GA --
        # and the dated snapshot that folds its levels differently still matches itself.
        ("deepseek-v4-pro", ("low", "high", "max")),
        ("deepseek-v4-flash", ("low", "high", "max")),
        ("deepseek-v4-pro-260425", ("high", "max")),
        ("glm-5-2", ("high", "max")),
        ("doubao-seed-unreleased", ("low", "medium", "high", "xhigh", "max")),
    ),
)
def test_ark_offers_only_the_depths_a_model_distinguishes(model, levels):
    provider = ProviderConfig(url=ARK, model=model, reasoning="high")

    assert reasoning_choices(provider) == ("off", *levels)
    # An upstream scale does not survive the trip through Ark: DeepSeek and GLM use Ark's.
    assert resolve(provider).reasoning_recipe == "ark.thinking-effort"


@pytest.mark.parametrize(
    ("model", "cap"),
    (
        ("doubao-seed-evolving", 128_000),
        ("deepseek-v4-flash", 128_000),
        ("glm-5-3-flash-260828", 128_000),
        # These cap the answer at 32k, so the agent recommendation does not fit and the ceiling wins.
        ("doubao-seed-1-8-251228", 32_000),
        ("doubao-seed-1-6-251015", 32_000),
        # A model whose ceiling is not documented keeps Ark's own default rather than a guess.
        ("doubao-seed-translation-250915", 0),
    ),
)
def test_ark_declares_the_output_cap_each_model_takes(model, cap):
    """Ark answers 4k when a request names none, which truncates an ordinary agent turn."""
    assert resolve(ProviderConfig(url=ARK, model=model)).output_max_tokens == cap
    # A configured cap is the user's call in both directions, including below the documented one.
    assert resolve(ProviderConfig(url=ARK, model=model, max_tokens=4_096)).output_max_tokens == 4_096


def test_ark_sends_no_prompt_cache_key(tmp_path):
    """Ark documents neither the parameter nor a cache key; its prefix cache needs no help."""
    client = ModelClient(session(tmp_path))
    provider = ProviderConfig(url=ARK, model="doubao-seed-evolving", reasoning="high")

    assert resolve(provider).prompt_cache_key is False
    assert client.prompt_cache_key(provider, None) == ""

@pytest.mark.parametrize(
    ("url", "model"),
    (
        ("https://api.moonshot.ai.evil.test/v1", "kimi-k3"),
        ("https://notmoonshot.cn/v1", "kimi-k3"),
        ("https://api.kimi.com.evil.test/coding/v1", "k3"),
        ("https://notz.ai/api/paas/v4", "glm-5.2"),
        ("https://notbigmodel.cn/api/paas/v4", "glm-5.2"),
    ),
)
def test_provider_compatibility_requires_a_real_domain_boundary(url, model):
    """A lookalike domain adopts none of the real endpoint's policy.

    What it does keep is the model's own reasoning format, which is deliberate: that is a fact
    about the model and applies wherever the model is served. The boundary exists to stop a
    domain from claiming an endpoint's caching, strictness, and tool contracts — the settings
    that describe the service — not to make a known model unrecognizable.
    """
    provider = ProviderConfig(url=url, model=model, reasoning="high", temperature=0.4)
    resolved = resolve(provider)

    assert resolved.prompt_cache_key is True
    assert resolved.strict_tools_active is False
    assert resolved.builtin_tools_by_wire is None
    assert resolve(ProviderConfig(url=url, model="other-model")).chat_reasoning == "off"

def test_unknown_provider_resolution_stays_generic_and_explicit_values_win():
    provider = ProviderConfig(
        url="https://gateway.example/v1/responses",
        model="custom-model",
        api="chat",
        chat_reasoning="enable_thinking",
        reasoning="low",
        temperature=0.4,
        strict_tools=True,
    )

    resolved = resolve(provider)

    assert resolved.api == "chat"
    assert resolved.chat_reasoning == "enable_thinking"
    assert resolved.reasoning_effort == "low"
    assert resolved.suppress_temperature is True
    assert resolved.prompt_cache_key is True
    assert resolved.strict_tools_active is False


@pytest.mark.parametrize(("host", "model", "requested", "effective"), [
    ("dashscope.aliyuncs.com", "kimi-k3.1-pro", "medium", "medium"),
    ("dashscope.aliyuncs.com", "kimi/kimi-k3.1-pro", "low", "max"),
    ("dashscope.aliyuncs.com", "MiniMax/MiniMax-M3.1-Flash", "off", "low"),
    ("api.moonshot.cn", "kimi-k3.1-pro", "medium", "high"),
    ("dashscope.aliyuncs.com", "qwen4-max", "medium", "high"),
    ("dashscope.aliyuncs.com", "qwen4-max-preview", "medium", "medium"),
    ("generativelanguage.googleapis.com", "gemini-4-carbon", "max", "high"),
    ("generativelanguage.googleapis.com", "gemini-4-neon", "max", "xhigh"),
])
def test_new_model_effort_matches_the_serving_endpoint(host, model, requested, effective):
    assert resolve(ProviderConfig(url=f"https://{host}/v1", model=model, reasoning=requested)).reasoning_effort == effective
