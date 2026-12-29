"""Generic offline UI contract, using synthetic packages and real Chromium only."""

import importlib.util
import os
import time
import zipfile
from contextlib import closing
from pathlib import Path

import pytest


def driver():
    module = "packages.openjiuwen_legacy_mcp.nocode_web"
    assert importlib.util.find_spec(module), "Offline web driver is missing"
    from packages.openjiuwen_legacy_mcp.nocode_web import WebDriver
    return WebDriver


@pytest.fixture
def chromium():
    pytest.importorskip("playwright.sync_api")
    cache = Path(os.getenv("PLAYWRIGHT_BROWSERS_PATH", Path(__file__).resolve().parents[1] / ".venv/ms-playwright"))
    shells = [p for p in cache.glob("chromium_headless_shell-*/**/*") if p.name in {
        "chrome-headless-shell.exe", "chrome-headless-shell", "headless_shell", "headless_shell.exe"
    }]
    if len(shells) != 1:
        pytest.skip("One isolated Chromium headless shell required")
    return shells[0]


def page(root, html):
    source = root / "local.html"
    source.write_text("<!doctype html><meta charset=utf-8>" + html, encoding="utf-8")
    return source


def field(app, label):
    [control] = [c for c in app.scan()["controls"] if c["label"] == label]
    return control


def act(app, label, value=""):
    app.perform(field(app, label)["id"], value)


def test_dynamic_form_select_checkbox_modal_detail_rows_and_readback(tmp_path, chromium):
    source = page(tmp_path, """
        <title>Workshop</title><button onclick="edit.showModal()">New</button>
        <dialog id="edit">
        <label for="n">名称</label><input id="n">
        <label>区<select onchange="other.hidden=false">
            <option value="h">Here</option><option value="t">There</option>
        </select></label>
        <section id="other" hidden><textarea placeholder="备注"></textarea></section>
        <label><input type="checkbox">Late</label>
        <table><thead><tr><th>Item</th><th>Count</th></tr></thead>
        <tbody id="lines"><tr><td><input></td><td><input type="number"></td></tr></tbody></table>
        <button onclick="lines.append(lines.rows[0].cloneNode(true))">Add</button>
        <button onclick="edit.close()">Done</button></dialog>""")
    with closing(driver()(source, tmp_path / "ui", chromium)) as app:
        assert app.scan()["title"] == "Workshop"
        original = field(app, "New")["id"]
        app.perform(original, "")
        assert "New" not in str(app.scan()["controls"])
        act(app, "名称", "原型")
        assert field(app, "名称")["value"] == "原型"
        assert field(app, "区")["options"] == ["Here", "There"]
        with pytest.raises(ValueError):
            act(app, "区", "t")
        act(app, "区", "There")
        act(app, "备注", "ABC")
        act(app, "Late", "true")
        assert field(app, "Late")["value"] == "true"
        act(app, "Add")
        lines = [c for c in app.scan()["controls"] if "Item" in c["label"]]
        assert len(lines) == 2 and lines[0]["label"] != lines[1]["label"]
        app.perform(lines[1]["id"], "second")
        assert field(app, lines[1]["label"])["value"] == "second"
        assert field(app, lines[0]["label"])["value"] == ""
        act(app, "Done")
        app.restart()
        assert field(app, "New")["id"] == original


def test_zip_resources_empty_table_alert_and_persistence_across_reopen(tmp_path, chromium):
    source, profile = tmp_path / "bundle.zip", tmp_path / "a"
    with zipfile.ZipFile(source, "w") as bundle:
        bundle.writestr("demo/index.html", """
            <input aria-label="Entry"><button onclick="store()">Store</button>
            <table><caption>Ledger</caption><thead><tr><th>Ref</th><th>Unit</th></tr></thead>
            <tbody id="results"></tbody></table><script src="./assets/a%20b.js?v=2"></script>""")
        bundle.writestr("demo/assets/a b.js", """
            document.title=location.origin;
            function store(){localStorage.setItem('entry',document.querySelector('input').value); alert("OK")}
            if(localStorage.entry){
                const row=results.insertRow(); row.insertCell().textContent=localStorage.entry;
                row.insertCell().textContent='pc'
            }""")
    with closing(driver()(source, profile, chromium)) as app:
        before = app.scan()
        [table] = before["tables"]
        assert table["headers"] == ["Ref", "Unit"] and table["rows"] == [] and table["complete"]
        assert table["label"] == "Ledger"
        assert before["title"].endswith(".invalid")
        with closing(driver()(source, tmp_path / "b", chromium)) as separate:
            assert separate.scan()["title"] != before["title"]
        act(app, "Entry", "X03")
        act(app, "Store")
        assert app.scan()["tables"][0]["rows"] == []
        app.restart()
        assert app.scan()["tables"] == [{**table, "rows": [["X03", "pc"]]}]
    with closing(driver()(source, profile, chromium)) as rebuilt:
        assert rebuilt.scan()["title"] == before["title"]
        assert rebuilt.scan()["tables"] == [{**table, "rows": [["X03", "pc"]]}]
    with pytest.raises(ValueError):
        driver()(page(tmp_path, "Other"), profile, chromium)


def test_visible_lists_only_and_incomplete_tables(tmp_path, chromium):
    source = page(tmp_path, """
        <ul aria-label="Entries"><li>One <b>A</b></li><li>Two B</li></ul>
        <table hidden><tr><td>private1</td></tr></table>
        <table><tr><th>Free</th></tr><tr hidden><td>private2</td></tr><tr><td>Hi</td></tr></table>
        <table aria-rowcount="7"><tr><th>Head</th></tr><tr><td>One</td></tr></table>
        <table><tr><th>Title</th><th>Password</th></tr><tr><td>One</td><td>private3</td></tr></table>
        <table><tr><th>Mixed</th></tr><tr><td><input value="in progress"></td></tr></table>""")
    with closing(driver()(source, tmp_path / "ui", chromium)) as app:
        state = app.scan()
        assert "private" not in str(state)
        [entries] = [t for t in state["tables"] if t["complete"]]
        assert entries["label"] == "Entries" and entries["rows"] == [["One A"], ["Two B"]]
        assert any(t["rows"] == [["Hi"]] and not t["complete"] for t in state["tables"])


def test_reject_untrusted_selectors_drift_hidden_ambiguous_sensitive_and_destructive(tmp_path, chromium):
    source = page(tmp_path, """
        <input type=password value=private1><input aria-label="API token" value=private2>
        <input name="password" placeholder="text" value=private3><input hidden value=private4>
        <input type="text" style="opacity:0" aria-label="Hidden" value=private5>
        <button aria-label="Save">Delete</button><input type=reset value=Clear>
        <button aria-label="Add"></button><button>同名</button><button>同名</button>
        <input readonly placeholder=Locked><input placeholder=Test maxlength=3>
        <button id="mut">Create</button><button onclick="mut.textContent='Changed'">Switch</button>
        <label>Set<select><option value="1">X</option><option value="2">X</option></select></label>""")
    with closing(driver()(source, tmp_path / "ui", chromium)) as app:
        state = app.scan()
        assert "private" not in str(state)
        assert {c["label"] for c in state["controls"] if c["enabled"]} == {"Create", "Switch", "Test"}
        with pytest.raises(ValueError):
            app.perform("#mut", "")
        with pytest.raises(ValueError):
            act(app, "Switch", "non-empty")
        create = field(app, "Create")
        act(app, "Switch")
        with pytest.raises(ValueError):
            app.perform(create["id"], "")
        with pytest.raises(ValueError):
            act(app, "Test", "longer")


def test_native_confirm_is_never_accepted(tmp_path, chromium):
    source = page(tmp_path, """
        <title>Safe</title>
        <button onclick="if(confirm('OK?'))localStorage.bad='yes'">Continue</button>
        <script>if(localStorage.bad)document.title='bad'</script>""")
    with closing(driver()(source, tmp_path / "ui", chromium)) as app:
        with pytest.raises(ValueError):
            act(app, "Continue")
        app.restart()
        assert app.scan()["title"] == "Safe"


def test_unsafe_role_overrides_ambiguous_options_and_obscured_fields(tmp_path, chromium):
    source = page(tmp_path, """
        <input type=password role=button value="private1">
        <input role=button value="private2">
        <label>Choice<select><option hidden value="bad">Equal</option>
            <option value="ok">Equal</option><option value="other">Other</option></select></label>
        <button id="delete">Send</button><button>Send</button>
        <div style="position:relative"><input aria-label="Covered" value="private3">
        <div style="position:absolute;inset:0;background:white"></div></div>""")
    with closing(driver()(source, tmp_path / "ui", chromium)) as app:
        state = app.scan()
        assert "private" not in str(state)
        assert not any(c["enabled"] for c in state["controls"])


def test_old_form_layout_distinguishes_same_caption_after_switch(tmp_path, chromium):
    source = page(tmp_path, """
        <form><table><tr><td>Parcel</td><td><input></td></tr></table></form>
        <section id="first"><button>Apply</button></section>
        <section id="second" hidden><button>Apply</button></section>
        <button onclick="first.hidden=true;second.hidden=false">Switch</button>""")
    with closing(driver()(source, tmp_path / "ui", chromium)) as app:
        act(app, "Parcel", "box")
        old = field(app, "Apply")
        act(app, "Switch")
        assert field(app, "Apply")["id"] != old["id"]
        with pytest.raises(ValueError):
            app.perform(old["id"], "")


def test_pagination_and_sensitive_key_value_table_are_not_a_complete_ledger(tmp_path, chromium):
    source = page(tmp_path, """
        <table><tr><td>API Key</td><td>private</td></tr></table>
        <table><tr><th>Ref</th></tr><tr><td>A</td></tr></table>
        <nav aria-label="Pagination"><button>Next ›</button></nav>""")
    with closing(driver()(source, tmp_path / "ui", chromium)) as app:
        state = app.scan()
        assert "private" not in str(state)
        assert state["tables"] and not any(t["complete"] for t in state["tables"])


def test_first_row_does_not_reidentify_headerless_table(tmp_path, chromium):
    source = page(tmp_path, """
        <table id="log"><caption>Entries</caption></table>
        <button onclick="log.insertRow().insertCell().textContent='ABC'">Add</button>""")
    with closing(driver()(source, tmp_path / "ui", chromium)) as app:
        [empty] = app.scan()["tables"]
        assert empty["complete"] and not empty["headers"] and not empty["rows"]
        act(app, "Add")
        [filled] = app.scan()["tables"]
        assert filled == {**empty, "headers": ["Column 1"], "rows": [["ABC"]]}


def test_only_single_full_width_empty_notice_with_headers_is_not_a_row(tmp_path, chromium):
    source = page(tmp_path, """
        <table><thead><tr><th>Code</th><th>Qty</th></tr></thead>
        <tbody id="data"><tr><td colspan="2">暂无记录</td></tr></tbody></table>
        <table><tr><th>Code</th></tr><tr><td>No records</td></tr></table>
        <table><tr><th>Code</th><th>Qty</th></tr><tr><td colspan=2>Unknown</td></tr></table>
        <table><tr><th>Code</th><th>Qty</th></tr><tr><td colspan=2>无数据</td></tr>
            <tr><td>A</td><td>2</td></tr></table>
        <button onclick="data.innerHTML='<tr><td>No data</td><td>2</td></tr>'">Add</button>""")
    with closing(driver()(source, tmp_path / "ui", chromium)) as app:
        empty, one, unknown, mixed = app.scan()["tables"]
        assert empty["headers"] == ["Code", "Qty"] and empty["complete"] and not empty["rows"]
        assert one["complete"] and one["rows"] == [["No records"]]
        assert not unknown["complete"] and unknown["rows"] == [["Unknown"]]
        assert not mixed["complete"] and mixed["rows"] == [["无数据"], ["A", "2"]]
        act(app, "Add")
        assert app.scan()["tables"][0] == {**empty, "rows": [["No data", "2"]]}


def test_sensitive_labels_and_dangerous_button_hints(tmp_path, chromium):
    source = page(tmp_path, """
        <input placeholder="Passcode" value=private1><input autocomplete="username" placeholder="Name" value=private2>
        <input aria-label="账号" value=private3><input name="bankAccount" aria-label="Payment" value=private4>
        <button title="Approve">Save</button><button aria-label="Login">Open</button>""")
    with closing(driver()(source, tmp_path / "ui", chromium)) as app:
        state = app.scan()
        assert "private" not in str(state)
        assert not any(c["enabled"] for c in state["controls"])


def test_review_unreadable_ledger_and_exact_white_space(tmp_path, chromium):
    source = page(tmp_path, """
        <div style="height:26px;overflow:hidden">
          <table><tr><th>Ref</th></tr><tr><td>A</td></tr><tr><td>B</td></tr></table>
        </div>
        <div style="position:relative">
          <table><tr><th>Code</th></tr><tr><td>X</td></tr></table>
          <div style="position:absolute;inset:0;background:white"></div>
        </div>
        <table><tr><th>ID</th></tr><tr><td><span hidden>private</span>A</td></tr></table>
        <table style="white-space:pre"><tr><th>Code</th></tr><tr><td>A  B</td></tr></table>
        <table><tr><th>Code</th></tr><tr><td>A  B</td></tr></table>""")
    with closing(driver()(source, tmp_path / "ui", chromium)) as app:
        clipped, covered, hidden, pre, normal = app.scan()["tables"]
        assert not any(t["complete"] for t in (clipped, covered, hidden))
        assert "private" not in str(hidden)
        assert pre["complete"] and pre["rows"] == [["A  B"]]
        assert normal["complete"] and normal["rows"] == [["A B"]]


def test_review_replacement_with_same_position_label_and_type(tmp_path, chromium):
    source = page(tmp_path, """
        <input id=x name=x aria-label="Code">
        <button onclick="document.querySelector('input').outerHTML='&lt;input id=y name=y aria-label=Code&gt;'">
          Switch
        </button>""")
    with closing(driver()(source, tmp_path / "ui", chromium)) as app:
        before = field(app, "Code")["id"]
        act(app, "Switch")
        assert field(app, "Code")["id"] != before
        with pytest.raises(ValueError):
            app.perform(before, "X")


def test_review_sensitive_controls_masked_options_and_hazardous_actions(tmp_path, chromium):
    source = page(tmp_path, """
        <input aria-label="SSN" value="private1">
        <input aria-label="ID" autocomplete="cc-name" value="private2">
        <label>Delete previous records<input type="checkbox" aria-label="Option"></label>
        <label>Option<input type="checkbox" id="clearAll"></label>
        <button>Save and pay</button><button>Click Save</button>
        <label>Opt<select><option>Regular</option><option>Clear all</option></select></label>
        <label>Choice<select><option>New</option><option hidden selected>private3</option></select></label>""")
    with closing(driver()(source, tmp_path / "ui", chromium)) as app:
        state = app.scan()
        assert "private" not in str(state)
        assert not any(c["enabled"] and (c["label"] == "Save and pay" or c["kind"] == "check"
                                         or "Clear all" in c["options"]) for c in state["controls"])
        assert field(app, "Click Save")["enabled"]
        with pytest.raises(ValueError):
            app.capture()


def test_capture_only_offline_viewport_to_memory_and_no_interaction(tmp_path, chromium):
    source = page(tmp_path, """
        <title>Static</title><input aria-label="Ref">
        <button onclick="document.title='Clicked'">Add</button>""")
    with closing(driver()(source, tmp_path / "ui", chromium)) as app:
        state = app.scan()
        png = app.capture()
        assert png.startswith(b"\x89PNG\r\n\x1a\n")
        assert not list(tmp_path.rglob("*.png"))
        assert app.scan() == state
    with pytest.raises(ValueError):
        app.capture()


@pytest.mark.parametrize("body", [
    "<input type=password value='xxxx'>",
    "<h1>Account password</h1><input value='xxxx'>",
    "<input autocomplete=cc-name placeholder=Name value='xxxx'>",
    "<input aria-label=SSN value='xxxx'>",
    "<script>let n=0;setInterval(()=>document.title=String(++n), 5)</script>",
])
def test_capture_rejects_sensitive_or_changing_view(tmp_path, chromium, body):
    with closing(driver()(page(tmp_path, body), tmp_path / "ui", chromium)) as app:
        with pytest.raises(ValueError):
            app.capture()
        assert not list(tmp_path.rglob("*.png"))


def test_drift_rejects_save_after_another_field_changes(tmp_path, chromium):
    source = page(tmp_path, """
        <title>Before</title><input aria-label="Code" id="entry" value="Expected">
        <button onclick="document.title='Clicked ' + entry.value">Save</button>
        <script>setTimeout(()=>entry.value='Changed',800)</script>""")
    with closing(driver()(source, tmp_path / "ui", chromium)) as app:
        entry, button = app.scan()["controls"]
        assert entry["value"] == "Expected"
        # A client modifying its copy must not overwrite the driver baseline.
        entry["value"] = "Changed"
        time.sleep(1.1)
        with pytest.raises(ValueError):
            app.perform(button["id"], "")
        assert app.scan()["title"] == "Before"


def test_drift_rejects_reidentified_table(tmp_path, chromium):
    source = page(tmp_path, """
        <table id="source"><tr><th>Code</th></tr></table>
        <button onclick="document.querySelector('table').id='other'">Change</button>""")
    with closing(driver()(source, tmp_path / "ui", chromium)) as app:
        before = app.scan()
        app.perform(before["controls"][0]["id"], "")
        assert app.scan()["tables"][0]["id"] != before["tables"][0]["id"]


def test_drift_filtered_table_and_out_of_viewport_action(tmp_path, chromium):
    source = page(tmp_path, """
        <input type=text placeholder="Filter" value="Blue">
        <button style="position:absolute;left:3000px">Save</button>
        <table><tr><th>Ref</th></tr><tr><td>A</td></tr></table>""")
    with closing(driver()(source, tmp_path / "ui", chromium)) as app:
        state = app.scan()
        assert not any(c["enabled"] and c["label"] == "Save" for c in state["controls"])
        assert not state["tables"][0]["complete"]
        act(app, "Filter", "")
        assert app.scan()["tables"][0]["complete"]


def test_no_external_connectivity_download_popup_or_arbitrary_file_access(tmp_path, chromium):
    (tmp_path / "side.js").write_text("document.title='bad'", encoding="utf8")
    source = page(tmp_path, """
        <script>
         document.title = typeof RTCPeerConnection;
         fetch('https://external.invalid/').then(()=>document.title='bad');
        </script><script src="side.js"></script>
        <a download href="local.html">Export</a><a target="_blank" href="local.html">Open</a>
        <a href="https://external.invalid/">External</a><button onclick="window.open('about:blank')">Popup</button>
        """)
    with closing(driver()(source, tmp_path / "ui", chromium)) as app:
        assert app.scan()["title"] == "undefined"
        assert {c["label"] for c in app.scan()["controls"]} == {"Popup"}
        act(app, "Popup")
        assert app.scan()["title"] == "undefined"


@pytest.mark.parametrize("names", [
    ["x/index.html", "y/index.html"], ["one.html", "two.htm"],
    ["index.htm", "../x.js"], ["index.html", "x\\y.js"], ["index.html", "INDEX.HTML"], ["file.txt"]
])
def test_reject_ambiguous_or_unsafe_package_before_launch(tmp_path, names):
    archive = tmp_path / "app.zip"
    with zipfile.ZipFile(archive, "w") as package:
        for name in names:
            package.writestr(name, "<title>demo</title>")
    with pytest.raises(ValueError):
        driver()(archive, tmp_path / "ui", tmp_path / "missing")
