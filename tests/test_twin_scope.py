from apps.ops_console.backend.event_bus import ConsoleEventBus


def test_twin_report_is_not_shared_across_apps_or_channels():
    bus = ConsoleEventBus()
    for kind in ("web", "desktop"):
        bus._update_state("twin_healed", {
            "app_type": kind, "profile_id": "A", "verification_report": {"total_count": 3}
        })
        assert bus.twin_verification_for("A", kind)["verification_report"]["total_count"] == 3
        assert not bus.twin_verification_for("B", kind)
        assert not bus.twin_verification_for("A", "desktop" if kind == "web" else "web")
    bus._update_state("twin_healed", {"verification_report": {"total_count": 15}})
    assert not bus.twin_verification_for(bus.active_profile_id, "web")
