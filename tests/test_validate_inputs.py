"""A saved openrouter_model is checked only when prompt_provider is openrouter.

Reported 2026-12-16: a workflow saved with meta/muse-spark-1.3 (no audio input, so never
in the dropdown) refused to queue with prompt_provider none, because ComfyUI's stock
dropdown check runs on every widget whether or not the node reads it.
"""

import pytest

from minimax_refpack import nodes

STALE = "meta/muse-spark-1.3"
NODES = [nodes.MiniMaxH3ReferencePack, nodes.MiniMaxH3ImageReferencePack]


@pytest.fixture(autouse=True)
def models(monkeypatch):
    monkeypatch.setattr(nodes.prompt, "available_models", lambda: ["google/gemini-3-flash-preview"])


@pytest.mark.parametrize("cls", NODES)
def test_both_nodes_take_over_the_model_check(cls):
    # ComfyUI skips its own dropdown check only for inputs named in VALIDATE_INPUTS.
    import inspect
    args = inspect.getfullargspec(cls.VALIDATE_INPUTS).args
    assert {"prompt_provider", "openrouter_model"} <= set(args)


@pytest.mark.parametrize("cls", NODES)
@pytest.mark.parametrize("provider", ["none", "local", False])
def test_stale_model_ignored_off_openrouter(cls, provider):
    assert cls.VALIDATE_INPUTS(prompt_provider=provider, openrouter_model=STALE) is True


@pytest.mark.parametrize("cls", NODES)
def test_stale_model_still_rejected_on_openrouter(cls):
    r = cls.VALIDATE_INPUTS(prompt_provider="openrouter", openrouter_model=STALE)
    assert isinstance(r, str) and STALE in r


@pytest.mark.parametrize("cls", NODES)
def test_listed_model_passes_on_openrouter(cls):
    assert cls.VALIDATE_INPUTS(prompt_provider="openrouter",
                               openrouter_model="google/gemini-3-flash-preview") is True


@pytest.mark.parametrize("cls", NODES)
def test_unknown_provider_rejected(cls):
    assert isinstance(cls.VALIDATE_INPUTS(prompt_provider="bogus", openrouter_model=""), str)
