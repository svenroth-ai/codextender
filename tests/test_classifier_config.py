"""The generated config wires LiteLLM's server-side auto mode classifier."""

import yaml

from codextender.config import CLASSIFIER_DEPLOYMENT, render_config_yaml
from codextender.judge import parse_judge


def _render(**kw):
    return yaml.safe_load(
        render_config_yaml(
            models=[("sol", "gpt-6.2-sol")],
            api_base="https://example.invalid",
            access_token="t",
            account_id=None,
            **kw,
        )
    )


def test_classifier_off_by_default_in_renderer():
    cfg = _render()
    assert "safeguards_classifier_model" not in cfg["general_settings"]
    assert [m["model_name"] for m in cfg["model_list"]] == ["sol"]


def test_classifier_deployment_uses_responses_bridge_without_stream_in_extra_body():
    cfg = _render(judge=parse_judge("codex-auto-review"))
    assert cfg["general_settings"]["safeguards_classifier_model"] == CLASSIFIER_DEPLOYMENT
    entry = next(m for m in cfg["model_list"] if m["model_name"] == CLASSIFIER_DEPLOYMENT)
    params = entry["litellm_params"]
    assert params["model"] == "openai/responses/codex-auto-review"
    # `stream` in extra_body would make LiteLLM hand the classifier a stream.
    assert params["extra_body"] == {"store": False}


def test_session_models_still_force_streaming():
    cfg = _render(judge=parse_judge("codex-auto-review"))
    sol = next(m for m in cfg["model_list"] if m["model_name"] == "sol")
    assert sol["litellm_params"]["extra_body"] == {"store": False, "stream": True}
    assert sol["litellm_params"]["model"] == "openai/gpt-6.2-sol"
