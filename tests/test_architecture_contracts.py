from atlas.contracts.requirements import DataRequirement, StrategyRequirements, validate_requirements


def test_optional_strategy_data_does_not_remove_safety_requirement_contract():
    # Strategy input gate may permit missing Mark Price, but the risk layer remains separate.
    strategy = StrategyRequirements("spot_like_signal", required=frozenset(), optional=frozenset({DataRequirement.MARK_PRICE}))
    check = validate_requirements(strategy, {})
    assert check.allowed
    # This test guards the separation of concerns: it does not assert risk approval.
