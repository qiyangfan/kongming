from kongming.auth.oidc_state import decode_states, encode_states, remove_state


def test_state_cookie_keeps_old_single_value_compatibility_and_filters_empty_parts() -> None:
    assert decode_states("old-state") == ["old-state"]
    assert decode_states("one..two.") == ["one", "two"]
    assert decode_states(None) == []


def test_state_cookie_deduplicates_in_order_and_keeps_latest_eight() -> None:
    assert encode_states(["a", "b", "a", "", "c"]) == "a.b.c"
    assert encode_states([str(value) for value in range(10)]) == "2.3.4.5.6.7.8.9"


def test_remove_state_returns_remaining_states_only_when_state_matches() -> None:
    states = ["first", "second", "third"]
    assert remove_state(states, "second") == ["first", "third"]
    assert remove_state(states, "missing") is None
    assert remove_state(["only"], "only") == []
