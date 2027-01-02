from asta.mobile.discovery import (
    is_mobile_discovery_file,
    propose_mobile_spec_checks,
    scan_mobile_text,
)


def test_android_manifest_signals():
    src = ('<manifest package="com.example.app">\n'
           '<uses-permission android:name="android.permission.CAMERA"/>\n'
           '<activity android:name=".MainActivity"/>\n</manifest>\n')
    sigs = scan_mobile_text("app/src/main/AndroidManifest.xml", src)
    kinds = {s["kind"] for s in sigs}
    assert "android_manifest" in kinds
    assert "android_permission" in kinds
    assert all(s["citation"].startswith("app/") for s in sigs)


def test_ios_and_maestro_signals():
    assert scan_mobile_text("ios/Info.plist", "<plist/>")[0]["group"] == "ios"
    sigs = scan_mobile_text(".maestro/login.yaml", "appId: com.example.app\n---\n- launchApp\n")
    assert any(s["kind"].startswith("maestro") for s in sigs)
    assert is_mobile_discovery_file(".maestro/login.yaml")
    assert not is_mobile_discovery_file("src/main.py")


def test_gradle_without_android_not_counted():
    assert scan_mobile_text("build.gradle", "plugins { id 'java' }") == []


def test_proposals_inferred():
    props = propose_mobile_spec_checks(
        [{"group": "android"}, {"group": "ios"}])
    assert props["android"][0]["expected_source"] == "inferred"
    assert not props["android"][0]["expected_confirmed"]
    assert props["ios"][0]["platform"] == "ios"


def test_index_and_usecases_and_cases(tmp_path):
    (tmp_path / "AndroidManifest.xml").write_text(
        '<manifest package="com.example.app">'
        '<activity android:name=".MainActivity"/></manifest>')
    (tmp_path / "main.py").write_text("def main():\n    pass\n")
    from asta.understand.index import build_index
    from asta.understand.usecases import deterministic_candidates

    index = build_index(tmp_path, project_id="p1")
    mobile = [s for f in index.files for s in f.protocol_signals
              if s["group"] in {"android", "ios", "mobile"}]
    assert mobile
    ucs = deterministic_candidates(index, project_id="p1")
    assert any("Android app" in u.title for u in ucs)

    from asta.cases.generate import generate_cases
    from asta.cases.models import Selection
    from asta.cases.selection import propose_selection, validate_selection

    for u in ucs:
        u.status = "approved"
    selection = propose_selection(ucs, index)
    assert "mobile_test" in selection.techniques
    validate_selection(Selection(types=["system"], techniques=["mobile_test"]))
    cases, _, _ = generate_cases(
        ucs, Selection(types=["system"], techniques=["mobile_test"]), index=index)
    assert any(c.technique == "mobile_test" for c in cases)
    assert all(c.expected_source == "inferred" for c in cases
               if c.technique == "mobile_test")
