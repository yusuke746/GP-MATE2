"""The 20 instruments, their correlation clusters and per-instrument data hooks.

Clusters come from the 2022-2026 10-day return correlation study: within a
cluster correlations run 0.6-0.98, so risk limits are applied per cluster,
not per symbol. Everything here is static configuration; nothing fetches.
"""

from __future__ import annotations

from dataclasses import dataclass, field

# CFTC datasets. Financial futures (currencies, equity indices) are in the
# Traders in Financial Futures report; commodities in the Disaggregated report.
COT_FINANCIAL = "financial"
COT_COMMODITY = "commodity"


@dataclass(frozen=True)
class CotLeg:
    """One futures market whose speculative positioning informs the symbol.

    sign = +1 when a long futures position means long the symbol, -1 when it
    means short the symbol (yen futures are long JPY, i.e. short USDJPY).
    """

    market: str
    dataset: str
    sign: int = 1


@dataclass(frozen=True)
class Instrument:
    symbol: str
    cluster: str
    kind: str  # index | metal | energy | fx
    currencies: tuple[str, ...]  # calendar currencies that move it
    news_terms: tuple[str, ...]  # whole-word terms that make a headline relevant
    cot: tuple[CotLeg, ...] = field(default_factory=tuple)
    futures_prefix: str = ""  # MT5 futures symbol prefix for term structure (oil, VIX)
    cluster_sign: int = 1  # +1: long the symbol = long the cluster's factor; -1: long = short it (EURUSD long = USD short)


_FX = {
    "EUR": CotLeg("EURO FX - CHICAGO MERCANTILE EXCHANGE", COT_FINANCIAL),
    "JPY": CotLeg("JAPANESE YEN - CHICAGO MERCANTILE EXCHANGE", COT_FINANCIAL),
    "GBP": CotLeg("BRITISH POUND - CHICAGO MERCANTILE EXCHANGE", COT_FINANCIAL),
    "AUD": CotLeg("AUSTRALIAN DOLLAR - CHICAGO MERCANTILE EXCHANGE", COT_FINANCIAL),
    "NZD": CotLeg("NZ DOLLAR - CHICAGO MERCANTILE EXCHANGE", COT_FINANCIAL),
    "CAD": CotLeg("CANADIAN DOLLAR - CHICAGO MERCANTILE EXCHANGE", COT_FINANCIAL),
    "CHF": CotLeg("SWISS FRANC - CHICAGO MERCANTILE EXCHANGE", COT_FINANCIAL),
}


def _leg(ccy: str, sign: int) -> CotLeg:
    base = _FX[ccy]
    return CotLeg(base.market, base.dataset, sign)


UNIVERSE: tuple[Instrument, ...] = (
    # --- US equity -------------------------------------------------------
    Instrument("US500Cash#", "us_equity", "index", ("USD",), ("s&p 500", "s&p", "wall street", "stocks", "nasdaq", "equities", "earnings"),
                cot=(CotLeg("E-MINI S&P 500 - CHICAGO MERCANTILE EXCHANGE", COT_FINANCIAL),), futures_prefix="US500-"),
    Instrument("US100Cash#", "us_equity", "index", ("USD",), ("nasdaq", "tech stocks", "nvidia", "ai stocks", "wall street", "stocks", "earnings"),
                cot=(CotLeg("NASDAQ MINI - CHICAGO MERCANTILE EXCHANGE", COT_FINANCIAL),), futures_prefix="US100-"),
    # --- Japan / Europe equity ------------------------------------------
    Instrument("JP225Cash#", "jp_eu_equity", "index", ("JPY", "USD"), ("nikkei", "japan stocks", "topix", "bank of japan", "boj"),
                cot=(CotLeg("NIKKEI STOCK AVERAGE YEN DENOM - CHICAGO MERCANTILE EXCHANGE", COT_FINANCIAL),), futures_prefix="JP225-"),
    Instrument("GER40Cash#", "jp_eu_equity", "index", ("EUR", "USD"), ("dax", "german stocks", "european stocks", "stoxx", "ecb"), futures_prefix="GER40-"),
    Instrument("UK100Cash#", "jp_eu_equity", "index", ("GBP", "USD"), ("ftse", "uk stocks", "bank of england", "boe"), futures_prefix="UK100-"),
    # --- Precious metals -------------------------------------------------
    Instrument("GOLD#", "precious", "metal", ("USD",), ("gold", "xauusd", "bullion", "gold price"),
                cot=(CotLeg("GOLD - COMMODITY EXCHANGE INC.", COT_COMMODITY),)),
    Instrument("SILVER#", "precious", "metal", ("USD",), ("silver", "xagusd", "precious metals"),
                cot=(CotLeg("SILVER - COMMODITY EXCHANGE INC.", COT_COMMODITY),)),
    Instrument("XPTUSD#", "precious", "metal", ("USD",), ("platinum", "pgm", "precious metals"),
                cot=(CotLeg("PLATINUM - NEW YORK MERCANTILE EXCHANGE", COT_COMMODITY),)),
    # --- Oil ---------------------------------------------------------------
    Instrument("BRENTCash#", "oil", "energy", ("USD",), ("brent", "oil", "crude", "opec", "eia"),
                cot=(CotLeg("BRENT LAST DAY - NEW YORK MERCANTILE EXCHANGE", COT_COMMODITY),), futures_prefix="BRENT-"),
    Instrument("OILCash#", "oil", "energy", ("USD",), ("wti", "oil", "crude", "opec", "eia", "inventories"),
                cot=(CotLeg("WTI-PHYSICAL - NEW YORK MERCANTILE EXCHANGE", COT_COMMODITY),), futures_prefix="OIL-"),
    # --- Dollar bloc -----------------------------------------------------
    Instrument("EURUSD#", "dollar", "fx", ("EUR", "USD"), ("euro", "eur/usd", "eurusd", "ecb", "lagarde", "eurozone"), cot=(_leg("EUR", 1),), cluster_sign=-1),
    Instrument("GBPUSD#", "dollar", "fx", ("GBP", "USD"), ("pound", "sterling", "gbp/usd", "gbpusd", "bank of england", "boe", "gilts"), cot=(_leg("GBP", 1),), cluster_sign=-1),
    Instrument("AUDUSD#", "dollar", "fx", ("AUD", "USD"), ("aussie", "aud/usd", "audusd", "rba", "australian dollar", "iron ore"), cot=(_leg("AUD", 1),), cluster_sign=-1),
    Instrument("NZDUSD#", "dollar", "fx", ("NZD", "USD"), ("kiwi", "nzd/usd", "nzdusd", "rbnz", "new zealand dollar"), cot=(_leg("NZD", 1),), cluster_sign=-1),
    Instrument("USDCAD#", "dollar", "fx", ("CAD", "USD"), ("loonie", "usd/cad", "usdcad", "bank of canada", "boc", "canadian dollar"), cot=(_leg("CAD", -1),)),
    Instrument("USDCHF#", "dollar", "fx", ("CHF", "USD"), ("franc", "usd/chf", "usdchf", "snb", "swiss"), cot=(_leg("CHF", -1),)),
    # --- Yen bloc -----------------------------------------------------------
    Instrument("USDJPY#", "yen", "fx", ("JPY", "USD"), ("yen", "usd/jpy", "usdjpy", "bank of japan", "boj", "intervention", "ministry of finance", "ueda"), cot=(_leg("JPY", -1),)),
    Instrument("EURJPY#", "yen", "fx", ("EUR", "JPY"), ("yen", "eur/jpy", "eurjpy", "euro", "bank of japan", "boj", "ecb"), cot=(_leg("EUR", 1), _leg("JPY", -1))),
    Instrument("GBPJPY#", "yen", "fx", ("GBP", "JPY"), ("yen", "gbp/jpy", "gbpjpy", "pound", "sterling", "bank of japan", "boj", "boe"), cot=(_leg("GBP", 1), _leg("JPY", -1))),
    # --- Cross -------------------------------------------------------------
    Instrument("EURGBP#", "cross", "fx", ("EUR", "GBP"), ("eur/gbp", "eurgbp", "euro", "pound", "sterling", "ecb", "bank of england", "boe"), cot=(_leg("EUR", 1), _leg("GBP", -1))),
)

CLUSTERS: tuple[str, ...] = tuple(dict.fromkeys(i.cluster for i in UNIVERSE))

# Headlines that matter to every instrument (macro backdrop).
MACRO_TERMS: tuple[str, ...] = (
    "fed", "fomc", "powell", "treasury yields", "dollar", "inflation", "cpi", "pce", "payrolls", "nonfarm",
    "recession", "tariff", "geopolitical", "risk-off", "risk off", "vix", "rate cut", "rate hike",
)

# Google News queries fetched once per run; each cluster also gets the macro set.
RSS_QUERIES: dict[str, tuple[str, ...]] = {
    "macro": ("Fed OR FOMC OR \"treasury yields\" OR \"dollar index\" OR inflation",),
    "us_equity": ("\"S&P 500\" OR Nasdaq OR \"Wall Street\" stocks",),
    "jp_eu_equity": ("Nikkei OR DAX OR FTSE stocks",),
    "precious": ("gold price OR silver price OR platinum OR bullion",),
    "oil": ("oil prices OR Brent OR WTI OR OPEC",),
    "dollar": ("euro OR sterling OR \"Australian dollar\" OR \"Canadian dollar\" forex",),
    "yen": ("\"Japanese yen\" OR \"Bank of Japan\" OR BOJ OR \"USD/JPY\" OR \"yen intervention\"",),
    "cross": ("ECB OR \"Bank of England\" OR \"EUR/GBP\"",),
}
RSS_STATIC: tuple[str, ...] = (
    "https://www.fxstreet.com/rss/news",
    "https://www.forexlive.com/feed/news",
)


def by_symbol(symbol: str) -> Instrument:
    for inst in UNIVERSE:
        if inst.symbol == symbol:
            return inst
    raise KeyError(symbol)


def in_cluster(cluster: str) -> tuple[Instrument, ...]:
    return tuple(i for i in UNIVERSE if i.cluster == cluster)
