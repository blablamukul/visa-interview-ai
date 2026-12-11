from backend.app.models import Report, RubricRegistryEntry


def test_m3_models_expose_durable_report_and_versioned_rubric_tables() -> None:
    assert Report.__tablename__ == "reports"
    assert RubricRegistryEntry.__tablename__ == "rubric_registry"
    assert {column.name for column in Report.__table__.columns} >= {
        "session_id",
        "status",
        "derived_metrics",
        "report_json",
        "model_registry_version",
        "prompt_version",
        "rubric_version",
        "task_attempts",
        "provider_attempts",
        "cost_microusd",
    }
