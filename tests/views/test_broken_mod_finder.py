from app.views.broken_mod_finder import BisectState


def _find(
    suspects: list[str], culprit: str, requires: dict[str, set[str]] | None = None
) -> BisectState:
    state = BisectState(list(suspects), requires or {})
    while not state.done:
        testing = state.next_round()
        if state.stuck:
            break
        state.answer(still_broken=culprit in testing)
    return state


def test_finds_culprit_in_about_log2_rounds() -> None:
    mods = [f"m{i}" for i in range(1000)]
    state = _find(mods, "m737")
    assert state.suspects == ["m737"]
    assert state.rounds <= 11


def test_dependencies_are_switched_on_with_their_dependents() -> None:
    # m0 needs m9; testing m0 must also switch m9 on
    state = BisectState([f"m{i}" for i in range(10)], {"m0": {"m9"}})
    testing = state.next_round()
    assert "m0" in testing and "m9" in testing
    state = _find([f"m{i}" for i in range(10)], "m9", {"m0": {"m9"}})
    assert state.suspects == ["m9"]


def test_stuck_when_everything_depends_on_everything() -> None:
    mods = ["a", "b"]
    state = BisectState(mods, {"a": {"b"}, "b": {"a"}})
    state.next_round()
    assert state.stuck
