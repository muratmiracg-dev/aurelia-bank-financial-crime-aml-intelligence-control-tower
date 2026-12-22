import pandas as pd
import pytest

from aurelia_aml.anomaly import score_anomalies
from aurelia_aml.exceptions import DataQualityError
from aurelia_aml.graph import build_graph_features, graph_summary
from aurelia_aml.kyc import score_kyc
from aurelia_aml.scenarios import run_scenarios


def test_kyc_scores_and_bands(analytics):
    frame = analytics["kyc"]
    assert frame["kyc_risk_score"].between(0, 100).all()
    assert set(frame["kyc_risk_band"]) <= {"LOW", "MEDIUM", "HIGH"}
    assert frame["kyc_overdue_flag"].any()
    assert frame["kyc_risk_band"].eq("HIGH").sum() >= 10


def test_kyc_missing_columns(config, demo):
    with pytest.raises(DataQualityError):
        score_kyc(demo["customers"].drop(columns="pep_flag"), config["assumptions"])


@pytest.mark.parametrize(
    ("field", "invalid_value"),
    [
        ("pep_flag", "False"),
        ("synthetic_watchlist_match", 0),
        ("beneficial_owner_complete", 1),
        ("source_of_funds_verified", None),
    ],
)
def test_kyc_rejects_ambiguous_boolean_values(config, demo, field, invalid_value):
    customers = demo["customers"].copy()
    customers[field] = customers[field].astype(object)
    customers.loc[customers.index[0], field] = invalid_value

    with pytest.raises(
        DataQualityError,
        match="KYC boolean fields require explicit true/false values",
    ):
        score_kyc(customers, config["assumptions"])


def test_anomaly_output(analytics):
    frame = analytics["anomaly"]
    assert frame["anomaly_score"].between(0, 100).all()
    assert 70 <= frame["anomaly_flag"].sum() <= 110
    assert frame["unique_counterparties"].ge(0).all()


def test_anomaly_is_reproducible(config, demo):
    first = score_anomalies(
        demo["transactions"],
        demo["customers"],
        config["assumptions"],
        config["scoring"],
        7,
    )
    second = score_anomalies(
        demo["transactions"],
        demo["customers"],
        config["assumptions"],
        config["scoring"],
        7,
    )
    pd.testing.assert_series_equal(first["anomaly_score"], second["anomaly_score"])


@pytest.mark.parametrize("contamination", [True, "0.05", 0, -0.1, 0.51, float("nan")])
def test_anomaly_rejects_invalid_contamination(config, demo, contamination):
    scoring = {
        **config["scoring"],
        "model_validation": {
            **config["scoring"]["model_validation"],
            "anomaly_contamination": contamination,
        },
    }
    with pytest.raises(ValueError, match="contamination"):
        score_anomalies(demo["transactions"], demo["customers"], config["assumptions"], scoring, 7)


@pytest.mark.parametrize("seed", [True, 7.5, "7"])
def test_anomaly_rejects_non_integer_seed(config, demo, seed):
    with pytest.raises(ValueError, match="seed"):
        score_anomalies(
            demo["transactions"],
            demo["customers"],
            config["assumptions"],
            config["scoring"],
            seed,
        )


def test_graph_output(analytics):
    frame = analytics["graph"]
    assert frame["graph_risk_score"].between(0, 100).all()
    assert frame["short_cycle_member"].sum() >= 24
    summary = graph_summary(frame)
    assert summary["customers_in_short_cycles"] >= 24
    assert summary["maximum_component_size"] >= 1

    customers = pd.DataFrame({"customer_id": pd.Series(dtype="string")})
    transactions = pd.DataFrame(
        {
            "customer_id": pd.Series(dtype="string"),
            "counterparty_id": pd.Series(dtype="string"),
            "transaction_id": pd.Series(dtype="string"),
            "amount_try": pd.Series(dtype="float64"),
            "timestamp": pd.Series(dtype="datetime64[ns]"),
        }
    )

    features = build_graph_features(transactions, customers)

    assert features.empty
    assert list(features.columns) == [
        "customer_id",
        "in_degree",
        "out_degree",
        "total_degree",
        "pagerank",
        "component_size",
        "short_cycle_member",
        "degree_percentile",
        "pagerank_percentile",
        "component_percentile",
        "graph_risk_score",
    ]
    assert graph_summary(features) == {
        "customers_in_short_cycles": 0,
        "maximum_component_size": 0,
        "p95_graph_risk_score": 0.0,
    }


@pytest.mark.parametrize("counterparty_id", [None, "", "   ", " C000001 "])
def test_graph_rejects_missing_or_untrimmed_counterparty_ids(demo, counterparty_id):
    transactions = demo["transactions"].head(1).copy()
    transactions["counterparty_id"] = transactions["counterparty_id"].astype(object)
    transactions.loc[transactions.index[0], "counterparty_id"] = counterparty_id

    with pytest.raises(ValueError, match="counterparty identifiers"):
        build_graph_features(transactions, demo["customers"].head(2).copy())


def test_all_scenarios_execute(analytics):
    hits = analytics["hits"]
    assert set(hits["scenario_id"]) == {
        "STRUCTURING",
        "RAPID_MOVEMENT",
        "DORMANT_REACTIVATION",
        "FUNNEL_MULE",
        "CIRCULAR_TRANSFER",
        "HIGH_RISK_GEOGRAPHY",
    }
    assert hits["source_transaction_ids"].str.len().gt(0).all()


def test_scenario_data_quality_errors(config, demo):
    with pytest.raises(DataQualityError):
        run_scenarios(
            demo["transactions"].drop(columns="amount_try"),
            demo["accounts"],
            config["scenarios"],
            config["assumptions"],
        )
    invalid = demo["transactions"].head(2).copy()
    invalid.loc[:, "amount_try"] = -1
    with pytest.raises(DataQualityError):
        run_scenarios(invalid, demo["accounts"], config["scenarios"], config["assumptions"])


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("amount_try", float("nan"), "finite and positive"),
        ("direction", "SIDEWAYS", "IN or OUT"),
        ("cash_flag", "False", "explicit true/false"),
    ],
)
def test_scenarios_reject_ambiguous_transaction_values(config, demo, field, value, message):
    invalid = demo["transactions"].copy()
    invalid[field] = invalid[field].astype(object)
    invalid.loc[invalid.index[0], field] = value
    with pytest.raises(DataQualityError, match=message):
        run_scenarios(invalid, demo["accounts"], config["scenarios"], config["assumptions"])


def test_scenarios_reject_duplicate_transaction_ids(config, demo):
    invalid = demo["transactions"].copy()
    invalid.loc[invalid.index[1], "transaction_id"] = invalid.loc[
        invalid.index[0], "transaction_id"
    ]
    with pytest.raises(DataQualityError, match="unique"):
        run_scenarios(invalid, demo["accounts"], config["scenarios"], config["assumptions"])


@pytest.mark.parametrize(
    "scenario,minimum_recall",
    [
        ("STRUCTURING", 0.95),
        ("RAPID_MOVEMENT", 0.95),
        ("DORMANT_REACTIVATION", 0.95),
        ("FUNNEL_MULE", 0.85),
        ("CIRCULAR_TRANSFER", 0.95),
        ("HIGH_RISK_GEOGRAPHY", 0.95),
    ],
)
def test_synthetic_holdout_recall(analytics, scenario, minimum_recall):
    row = analytics["performance"].loc[analytics["performance"]["scenario_id"] == scenario].iloc[0]
    assert row["recall"] >= minimum_recall


def _dormant_case(config, days_dormant_before_activity):
    """One dormant account with a single material inflow some days after going dormant."""
    as_of = pd.Timestamp(config["assumptions"]["as_of_date"])
    accounts = pd.DataFrame(
        {
            "account_id": ["A1"],
            "customer_id": ["C1"],
            "dormant_flag": [True],
            "dormant_since": [as_of - pd.to_timedelta(days_dormant_before_activity + 1, unit="D")],
        }
    )
    transactions = pd.DataFrame(
        {
            "transaction_id": ["T1"],
            "timestamp": [as_of - pd.to_timedelta(1, unit="D")],
            "customer_id": ["C1"],
            "account_id": ["A1"],
            "direction": ["IN"],
            "counterparty_id": ["EXT1"],
            "counterparty_country": ["TR"],
            "transaction_type": ["WIRE_TRANSFER"],
            "amount_try": [250_000.0],
            "cash_flag": [False],
        }
    )
    hits = run_scenarios(transactions, accounts, config["scenarios"], config["assumptions"])
    return hits.loc[hits["scenario_id"] == "DORMANT_REACTIVATION"]


def test_dormant_reactivation_requires_the_governed_dormancy_period(config):
    # The configured dormant_days (180) was ignored: activity a few days after an
    # account was flagged dormant counted as a reactivation of a long-dormant account.
    period = int(config["scenarios"]["scenarios"]["DORMANT_REACTIVATION"]["dormant_days"])
    assert _dormant_case(config, period - 30).empty
    assert len(_dormant_case(config, period + 30)) == 1


def test_dormant_reactivation_requires_dormant_since_dates(config):
    accounts = pd.DataFrame(
        {
            "account_id": ["A1"],
            "customer_id": ["C1"],
            "dormant_flag": [True],
            "dormant_since": [pd.NaT],
        }
    )
    transactions = pd.DataFrame(
        {
            "transaction_id": ["T1"],
            "timestamp": [pd.Timestamp(config["assumptions"]["as_of_date"])],
            "customer_id": ["C1"],
            "account_id": ["A1"],
            "direction": ["IN"],
            "counterparty_id": ["EXT1"],
            "counterparty_country": ["TR"],
            "transaction_type": ["WIRE_TRANSFER"],
            "amount_try": [250_000.0],
            "cash_flag": [False],
        }
    )
    with pytest.raises(DataQualityError, match="dormant-since date"):
        run_scenarios(transactions, accounts, config["scenarios"], config["assumptions"])
