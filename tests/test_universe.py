from gpmate2.universe import CLUSTERS, COT_COMMODITY, COT_FINANCIAL, UNIVERSE, by_symbol, in_cluster


def test_twenty_unique_symbols_in_seven_clusters() -> None:
    symbols = [i.symbol for i in UNIVERSE]
    assert len(symbols) == 20 and len(set(symbols)) == 20
    assert set(CLUSTERS) == {"us_equity", "jp_eu_equity", "precious", "oil", "dollar", "yen", "cross"}
    assert sum(len(in_cluster(c)) for c in CLUSTERS) == 20


def test_cot_legs_are_well_formed() -> None:
    for inst in UNIVERSE:
        for leg in inst.cot:
            assert leg.dataset in (COT_FINANCIAL, COT_COMMODITY)
            assert leg.sign in (1, -1)
            assert " - " in leg.market  # CFTC market name includes the exchange
    # Yen futures long = short USDJPY; euro futures long = long EURUSD.
    assert by_symbol("USDJPY#").cot[0].sign == -1
    assert by_symbol("EURUSD#").cot[0].sign == 1
    assert {leg.sign for leg in by_symbol("EURGBP#").cot} == {1, -1}


def test_every_instrument_has_calendar_currencies_and_terms() -> None:
    for inst in UNIVERSE:
        assert inst.currencies and inst.news_terms
        assert inst.symbol.endswith("#")
