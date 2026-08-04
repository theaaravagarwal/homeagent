from scripts.discover_home_network import avahi_records, discover, display_name
from scripts.link_hue import discover_hue_bridge, validate_bridge_url


def test_network_discovery_classifies_only_known_local_advertisements() -> None:
    records = "\n".join(
        [
            "=;wlan0;IPv4;Philips hue - 001788FFFE2D1FF6;_hap._tcp;local;"
            'hue.local;10.0.0.2;8080;"md=BSB002"',
            "=;wlan0;IPv4;Lutron Smart Bridge 2;_hap._tcp;local;"
            'lutron.local;10.0.0.3;4548;"md=L-BDG2-WH"',
            "=;wlan0;IPv4;Matter device;_matter._tcp;local;"
            'matter.local;10.0.0.61;5540;"VP=4933+40961"',
            "=;wlan0;IPv4;Unknown;_ssh._tcp;local;unknown.local;10.0.0.77;22;",
        ]
    )

    found = discover(records)

    assert [(item.protocol, item.onboarding) for item in found] == [
        ("Lutron/HomeKit bridge", "home_assistant_recommended"),
        ("Matter accessory", "matter_commissioning_required"),
        ("Philips Hue local bridge", "direct_hue"),
    ]


def test_network_discovery_deduplicates_advertisements() -> None:
    record = "=;wlan0;IPv4;Unknown lamp;_hap._tcp;local;lamp.local;10.0.0.8;80;"
    found = discover(f"{record}\n{record}")
    assert len(found) == 1
    assert found[0].onboarding == "homekit_review_required"


def test_manual_hue_bridge_requires_a_private_numeric_origin() -> None:
    assert validate_bridge_url("http://10.0.0.2:8080") == "http://10.0.0.2:8080"
    assert validate_bridge_url("http://hue.local") is None
    assert validate_bridge_url("https://10.0.0.2") is None
    assert validate_bridge_url("http://8.8.8.8") is None


def test_discovery_queries_each_mdns_service_separately(monkeypatch) -> None:
    calls: list[list[str]] = []

    class Completed:
        def __init__(self, stdout: str) -> None:
            self.stdout = stdout

    def fake_run(command: list[str], **_: object) -> Completed:
        calls.append(command)
        return Completed(command[-1])

    monkeypatch.setattr("scripts.discover_home_network.subprocess.run", fake_run)

    assert avahi_records() == "_hap._tcp\n_matter._tcp"
    assert calls == [
        ["avahi-browse", "-rtkp", "_hap._tcp"],
        ["avahi-browse", "-rtkp", "_matter._tcp"],
    ]


def test_discovery_normalizes_labels_and_deduplicates_matter_advertisements() -> None:
    records = "\n".join(
        [
            "=;wlan0;IPv4;Smart\\032Bridge\\0322;_hap._tcp;local;lutron.local;10.0.0.3;4548;"
            '"md=Smart Bridge 2"',
            "=;wlan0;IPv4;fabric-a;_matter._tcp;local;matter.local;10.0.0.23;5540;",
            "=;wlan0;IPv4;fabric-b;_matter._tcp;local;matter.local;10.0.0.23;5540;",
        ]
    )

    found = discover(records)

    assert display_name("Primary\\032bedroom") == "Primary bedroom"
    assert [(item.name, item.protocol) for item in found] == [
        ("Smart Bridge 2", "Lutron/HomeKit bridge"),
        ("fabric-a", "Matter accessory"),
    ]


def test_hue_linker_recognizes_avahi_escaped_bridge_name(monkeypatch) -> None:
    class Completed:
        stdout = (
            "=;wlan0;IPv4;Philips\\032Hue\\032HomeKit;_hap._tcp;local;"
            'hue.local;10.0.0.2;8080;"md=BSB002"\n'
        )

    monkeypatch.setattr("scripts.link_hue.subprocess.run", lambda *_args, **_kwargs: Completed())

    assert discover_hue_bridge() == "http://10.0.0.2"
