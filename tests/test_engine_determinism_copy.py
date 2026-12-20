"""The determinism property copies world and orders before either tick runs."""

from pathlib import Path


def test_the_determinism_check_copies_inputs_before_either_tick():
    src = Path(__file__).with_name("test_engine_properties.py").read_text()
    start = src.index("def test_a_tick_is_a_function_of_its_inputs")
    body = src[start : src.index("\n# -- the confirmed price", start)]
    assert body.index("deepcopy") < body.index("run_tick")
