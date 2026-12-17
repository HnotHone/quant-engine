# SPDX-License-Identifier: MIT
# Copyright (c) 2026 SA
from pathlib import Path

import pytest

from quant_engine.rules import RulesError, load_rules, parse_rules

ROOT = Path(__file__).resolve().parents[1]


def test_sample_rules_file_parses():
    rules = load_rules(ROOT / "configs" / "rules.txt")
    assert [c.name for c in rules.asset_classes] == ["Metals", "FX", "INDX", "CRYPTO"]
    assert rules.risk.tll_pct == 5 and rules.risk.hll_pct == 10 and rules.risk.reward_pct == 20 and rules.risk.dll_pct == 20
    assert rules.settings.poll_seconds == 15
    assert any("aggressive" in w for w in rules.warnings)


def test_user_original_format():
    text = """
    ASSETS : (Expects symbols )

    Metals : XAUUSD , XAGUSD
    FX     : EURUSD, GBPUSD
    STOCKS ()

    # All % are of Equity
    RISK
    TLL : 5% , HLL : 10%

    REWARD: 20%
    """
    rules = parse_rules(text)
    assert rules.asset_classes[0].symbols == ("XAUUSD", "XAGUSD")
    assert rules.risk.dll_pct == 20.0  # default
    assert any("STOCKS" in w for w in rules.warnings)


def test_per_class_override():
    rules = parse_rules("ASSETS\nCRYPTO : BTCUSD, ETHUSD : TLL 1%, HLL 2%\nFX : EURUSD\nRISK\nTLL: 0.5%, HLL: 1%, REWARD: 2%\n")
    crypto, fx = rules.asset_classes
    assert crypto.symbols == ("BTCUSD", "ETHUSD")
    assert (crypto.risk.tll_pct, crypto.risk.hll_pct, crypto.risk.reward_pct) == (1, 2, 2)
    assert fx.risk.tll_pct == 0.5


@pytest.mark.parametrize("text, msg", [
    ("ASSETS\nFX : EURUSD\nRISK\nTLL: 5%, REWARD: 2%", "HLL"),
    ("ASSETS\nFX : EURUSD\nRISK\nTLL: 5%, HLL: 2%, REWARD: 2%", "cannot exceed"),
    ("RISK\nTLL: 1%, HLL: 2%, REWARD: 2%", "no asset classes"),
    ("ASSETS\nFX : EURUSD\nFX2 : EURUSD\nRISK\nTLL: 1%, HLL: 2%, REWARD: 2%", "more than one class"),
    ("ASSETS\nFX : EURUSD\nRISK\nTLL: 1%, HLL: 2%, REWARD: 2%\nSETTINGS\nbogus : 1", "unknown setting"),
    ("ASSETS\nFX : EURUSD\nRISK\nTLL: 1%, HLL: 2%, REWARD: 2%\nwhat is this", "cannot parse"),
])
def test_invalid_rules(text, msg):
    with pytest.raises(RulesError, match=msg):
        parse_rules(text)
