import pytest

from bazarr_plugin_sdk.contributions import (
    CANONICAL_EVENTS,
    MAX_ACTIONS,
    MAX_EVENTS,
    MAX_INTERVAL_DAYS,
    MAX_OPTIONS_PER_SLOT,
    MAX_TASKS,
    MAX_WEBHOOKS,
    MEDIA_TYPES,
    MIN_INTERVAL_MINUTES,
    empty_contributions,
    validate_contributions,
    validate_cron_expression,
    validate_schedule,
)


def test_constants_match_host_contract():
    assert CANONICAL_EVENTS == {"subtitle_downloaded", "subtitle_upgraded", "media_imported", "subtitle_missing"}
    assert MEDIA_TYPES == {"episode", "movie", "sports", "source"}
    assert (MIN_INTERVAL_MINUTES, MAX_INTERVAL_DAYS) == (15, 365)
    assert (MAX_ACTIONS, MAX_TASKS, MAX_EVENTS, MAX_WEBHOOKS, MAX_OPTIONS_PER_SLOT) == (64, 32, 16, 32, 64)
    assert empty_contributions() == {
        "subtitle_actions": [],
        "media_actions": [],
        "tasks": [],
        "events": [],
        "webhooks": [],
        "selectable_options": {},
    }


@pytest.mark.parametrize(
    "expr",
    [
        "*/15 * * * *",
        "0 3 * * *",
        "0,30 1-5 * * mon-fri",
        "15 0 * jan,jun 0-6",
        "0 0 29 2 *",
        "55,0 0,23 * * mon,wed,fri",
        "  0   6   *   *   sun  ",
    ],
)
def test_validate_cron_expression_accepts_valid_apscheduler_crons(expr):
    assert validate_cron_expression(expr) == expr.strip()


@pytest.mark.parametrize(
    "expr",
    [
        "",
        "   ",
        "* * * *",
        "0 * * * * *",
        "0 0 * * 7",  # APScheduler 3.x uses mon=0..sun=6 and rejects 7
        "0 0 * * sun-mon",  # reversed range
        "0 0 * * mon-5",  # mixed name and number
        "0 0 * jan-6 *",  # mixed name and number
        "0 0 * * mon-fri/2",  # step on named range
        "0 0 * * mon/2",  # step on named value
        "0 0 * jan/2 *",  # step on named month
        "0 0 * * \u0661",  # non-ASCII Arabic-Indic digit
        "\u00b2 0 * * *",  # non-ASCII superscript digit
        "0 0 31 2 *",  # impossible date
        "0 0 31 4 *",  # impossible date
        "*/5 * * * *",  # sub-15-minute
        "0,14 * * * *",  # 14-minute gap
        "* * 15 * *",  # every minute on day 15
        "55,0 1,2 * * *",  # hour-boundary wrap (5-minute gap 01:55 -> 02:00)
        "55,0 0,23 * * *",  # midnight wrap every day
        "55,0 0,23 1,28 2,3 *",  # non-leap Feb 28 23:55 -> Mar 1 00:00
        "55,0 0,23 1,31 1,12 *",  # Dec 31 23:55 -> Jan 1 00:00
        "55,0 0,23 28,29 2 thu,fri",  # leap year adjacent days
        "0/0 * * * *",
        "0 0 * * foo",
        "0 0 * * mon,,tue",
        "0 0 * * *\x00",
    ],
)
def test_validate_cron_expression_rejects_invalid_or_too_frequent(expr):
    with pytest.raises(ValueError):
        validate_cron_expression(expr)


def test_validate_schedule_rules():
    assert validate_schedule({"type": "manual"}) == {"type": "manual"}
    assert validate_schedule({"type": "interval", "minutes": 15}) == {"type": "interval", "minutes": 15}
    assert validate_schedule({"type": "interval", "hours": 6}) == {"type": "interval", "hours": 6}
    assert validate_schedule({"type": "interval", "days": 365}) == {"type": "interval", "days": 365}
    assert validate_schedule({"type": "cron", "expression": " 0 */2 * * * "}) == {
        "type": "cron",
        "expression": "0 */2 * * *",
    }
    for bad in (
        None,
        "manual",
        {"type": "unknown"},
        {"type": "interval"},
        {"type": "interval", "minutes": 15, "hours": 1},
        {"type": "interval", "minutes": 14},
        {"type": "interval", "minutes": True},
        {"type": "interval", "days": 366},
        {"type": "interval", "days": 10**20},
        {"type": "cron", "expression": 123},
        {"type": "cron", "expression": "*/5 * * * *"},
    ):
        with pytest.raises(ValueError):
            validate_schedule(bad)


def test_validate_contributions_normalizes_full_payload():
    assert validate_contributions("my_plugin", None) == empty_contributions()
    out = validate_contributions(
        "my_plugin",
        {
            "subtitle_actions": [
                {
                    "id": "repair",
                    "label": "Repair",
                    "supports_preview": True,
                    "formats": ["srt", "srt"],
                    "profiles": [{"id": "fast", "label": "Fast"}],
                }
            ],
            "media_actions": [{"id": "run_all", "label": "Run all", "media_types": ["movie", "movie"]}],
            "tasks": [{"id": "sweep", "name": "Sweep", "schedule": {"type": "interval", "hours": 4}}],
            "events": ["subtitle_downloaded", {"event": "media_imported", "priority": 50}],
            "webhooks": [{"id": "hook", "enabled": True, "require_signature": True, "secret_field": "sig_key"}],
            "selectable_options": {
                "fallback_workflow": [{"id": "wf-1", "label": "WF 1"}, {"id": "wf-1", "label": "Dup"}]
            },
        },
        host_only_secret_fields={"sig_key"},
    )
    assert out["subtitle_actions"][0]["op"] == "process"
    assert out["subtitle_actions"][0]["requires_existing_subtitle"] is True
    assert out["subtitle_actions"][0]["group"] == "Plugin Tools"
    assert out["subtitle_actions"][0]["formats"] == ["srt"]
    assert out["media_actions"][0]["op"] == "run"
    assert out["media_actions"][0]["requires_existing_subtitle"] is False
    assert out["media_actions"][0]["media_types"] == ["movie"]
    assert out["events"] == [
        {"event": "subtitle_downloaded", "priority": 100},
        {"event": "media_imported", "priority": 50},
    ]
    assert out["webhooks"][0]["rate_limit_per_minute"] == 30
    assert out["selectable_options"] == {
        "fallback_workflow": [{"plugin_id": "my_plugin", "id": "wf-1", "label": "WF 1", "description": ""}]
    }


def test_validate_contributions_host_only_secret_fields_and_skip_invalid():
    raw = {
        "webhooks": [{"id": "hook", "enabled": True, "require_signature": True, "secret_field": "webhook_secret"}],
    }
    # None skips manifest cross-check while still checking secret_field shape.
    assert (
        validate_contributions("p", raw, host_only_secret_fields=None)["webhooks"][0]["secret_field"]
        == "webhook_secret"
    )
    # Empty set fails closed (e.g. plugin with no settings page).
    with pytest.raises(ValueError, match="host_only"):
        validate_contributions("p", raw, host_only_secret_fields=frozenset())
    # Matching set passes.
    assert validate_contributions("p", raw, host_only_secret_fields=frozenset({"webhook_secret"}))["webhooks"]
    # Invalid secret_field shape still rejected when host_only_secret_fields is None.
    with pytest.raises(ValueError):
        validate_contributions(
            "p",
            {"webhooks": [{"id": "hook", "require_signature": True, "secret_field": "bad\x00key"}]},
            host_only_secret_fields=None,
        )

    warnings: list[str] = []
    mixed = {
        "tasks": [
            {"id": "ok", "name": "OK", "schedule": {"type": "manual"}},
            {"id": "BAD ID", "name": "Nope", "schedule": {"type": "manual"}},
        ],
        "events": ["subtitle_downloaded", "bogus_event"],
        "selectable_options": {
            "BAD SLOT": [{"id": "x"}],
            "fallback_workflow": [{"id": "ok-1", "label": "One"}, {"id": "BAD"}],
        },
    }
    cleaned = validate_contributions("p", mixed, skip_invalid=True, on_warning=warnings.append)
    assert [t["id"] for t in cleaned["tasks"]] == ["ok"]
    assert cleaned["events"] == [{"event": "subtitle_downloaded", "priority": 100}]
    assert [o["id"] for o in cleaned["selectable_options"]["fallback_workflow"]] == ["ok-1"]
    assert len(warnings) == 4


def test_validate_contributions_option_slots():
    # Absent or empty option_slots stays omitted for backward compatibility.
    assert "option_slots" not in validate_contributions("p", {})
    assert "option_slots" not in validate_contributions("p", {"option_slots": {}})
    assert "option_slots" not in validate_contributions("p", {"option_slots": None})

    out = validate_contributions(
        "p",
        {
            "option_slots": {
                "fallback_workflow": {
                    "label": "  Fallback workflow  ",
                    "description": "Runs when standard providers miss",
                    "extra": "dropped",
                },
                "empty_slot": {"label": "   ", "description": ""},
                "desc_only": {"description": "Just a description"},
            }
        },
    )
    assert out["option_slots"] == {
        "fallback_workflow": {
            "label": "Fallback workflow",
            "description": "Runs when standard providers miss",
        },
        "desc_only": {"description": "Just a description"},
    }

    for bad in (
        {"option_slots": ["not-a-dict"]},
        {"option_slots": {"BAD SLOT": {"label": "x"}}},
        {"option_slots": {"ok": "not-a-dict"}},
        {"option_slots": {"ok": {"label": 123}}},
        {"option_slots": {"ok": {"label": "a" * 129}}},
        {"option_slots": {"ok": {"description": "b" * 257}}},
        {"option_slots": {"ok": {"label": "bad\x00label"}}},
    ):
        with pytest.raises(ValueError):
            validate_contributions("p", bad)

    warnings: list[str] = []
    skipped = validate_contributions(
        "p",
        {
            "option_slots": {
                "BAD": {"label": "nope"},
                "partial": {"label": "Valid", "description": 999},
            }
        },
        skip_invalid=True,
        on_warning=warnings.append,
    )
    assert skipped["option_slots"] == {"partial": {"label": "Valid"}}
    assert len(warnings) == 2


def test_validate_contributions_rejects_reserved_option_slots():
    from bazarr_plugin_sdk import contributions as contrib_mod
    from bazarr_plugin_sdk import manifest_schema

    assert contrib_mod.RESERVED_OPTION_SLOTS == frozenset({"constructor", "__proto__", "prototype"})
    assert contrib_mod.RESERVED_OPTION_SLOTS == manifest_schema.RESERVED_OPTION_SLOTS
    assert "RESERVED_OPTION_SLOTS" in contrib_mod.__all__

    for reserved in ("constructor", "__proto__", "prototype"):
        with pytest.raises(ValueError, match="selectable_options"):
            validate_contributions("p", {"selectable_options": {reserved: [{"id": "a", "label": "A"}]}})
        with pytest.raises(ValueError, match="option_slots"):
            validate_contributions("p", {"option_slots": {reserved: {"label": "Reserved"}}})

    warnings: list[str] = []
    cleaned = validate_contributions(
        "p",
        {
            "selectable_options": {
                "constructor": [{"id": "x"}],
                "__proto__": [{"id": "x"}],
                "prototype": [{"id": "x"}],
                "valid_slot": [{"id": "ok", "label": "OK"}],
            },
            "option_slots": {
                "constructor": {"label": "Nope"},
                "__proto__": {"label": "Nope"},
                "prototype": {"label": "Nope"},
                "valid_slot": {"label": "Valid"},
            },
        },
        skip_invalid=True,
        on_warning=warnings.append,
    )
    assert list(cleaned["selectable_options"]) == ["valid_slot"]
    assert cleaned["option_slots"] == {"valid_slot": {"label": "Valid"}}
    assert len(warnings) == 6
