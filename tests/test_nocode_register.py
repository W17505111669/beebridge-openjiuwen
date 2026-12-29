"""Multi-language verbs and table metadata have no per-program dependencies."""
from contextlib import closing

import pytest

from packages.swarm_agents.nocode_rules import button
from tests.test_nocode_web import chromium as chromium, driver, page


@pytest.mark.parametrize("label",[
    "Guardar","Registrar","Añadir","Enregistrer","Ajouter","Speichern",
    "Salvar","Inserir","Salva","Opslaan","Zapisz","保存する","저장","Сохранить",
])
def test_exact_single_verb(label):
    assert button(label,"save")


@pytest.mark.parametrize("label",[
    "Eliminar","Supprimer","Speichern und bezahlen","Guardar, publicar","Enregistrer et envoyer",
    "Pay or save","Confirm and submit","Enviar pago","Borrar registro","保存并发货","Approve",
    "Save y pagar","Save und bezahlen","Save et supprimer","Save eliminar","Add transfer",
])
def test_no_mixed_or_destructive_command(label):
    assert not button(label,"save") and not button(label,"open")


def test_localized_form_navigation():
    assert button("Nouveau","open") and button("Neu","open")
    assert not button("Guardar","open") and not button("Enregistrer","open")


def test_separate_action_widgets_from_row_values(tmp_path,chromium):
    html="""
    <table><tr><th>Key</th><th>Town</th></tr>
    <tr><td>K1</td><td>Town1</td><td><button>Edit</button></td><td><button>Remove</button></td></tr>
    <tr><td>K2</td><td>Town2</td><td><button>Edit</button></td><td><button>Remove</button></td></tr></table>
    <table><tr><th>Key</th><th>Actions</th></tr>
    <tr><td>K1</td><td><input type="button" value="Edit"><input type="button" value="Delete"></td></tr>
    </table>"""
    with closing(driver()(page(tmp_path,html),tmp_path/"ui",chromium)) as app:
        s=app.scan()
        first,second=s["tables"]
        assert first["complete"] and first["rows"]==[["K1","Town1"],["K2","Town2"]]
        assert second["complete"] and second["rows"][0][0]=="K1"
        assert not s["controls"]


@pytest.mark.parametrize("extra",[
    "Unread data",'<span hidden>Missing</span><button>Edit</button>',
    '<input type=text value="secret">','<button disabled>Unknown</button>',
    '<button>More records</button>', '<button>Next page</button>',
    '<button>Details</button>123','<button>Approve</button>',
])
def test_no_unknown_or_partial_column_can_be_dropped(tmp_path,chromium,extra):
    html='<table><tr><th>Ref</th></tr><tr><td>K1</td><td>'+extra+'</td></tr></table>'
    with closing(driver()(page(tmp_path,html),tmp_path/"ui",chromium)) as app:
        assert not app.scan()["tables"][0]["complete"]


def test_projection_requires_uniform_row_structure(tmp_path,chromium):
    html="""<table><tr><th>Code</th></tr>
    <tr><td>One</td><td><button>Edit</button></td></tr>
    <tr><td>Two</td></tr></table>"""
    with closing(driver()(page(tmp_path,html),tmp_path/"ui",chromium)) as app:
        assert not app.scan()["tables"][0]["complete"]


def test_interactive_content_never_supplies_a_readback(tmp_path,chromium):
    markup="""<table><thead><tr><th>Code</th><th></th></tr></thead>
      <tbody><tr><td>AB1</td><td><button>Edit</button></td></tr>
      <tr><td>AB2</td><td><a href="#">Edit</a></td></tr></tbody></table>"""
    with closing(driver()(page(tmp_path,markup),tmp_path/"ui",chromium)) as app:
        table,=app.scan()["tables"]
        assert table["rows"]==[["AB1",""],["AB2",""]]


def test_mixed_action_and_data_must_not_hide_an_existing_value(tmp_path,chromium):
    markup="""<table><tr><th>Key</th><th>Group</th></tr>
    <tr><td>XZ</td><td><span>Group A</span><button>Update</button></td></tr></table>"""
    with closing(driver()(page(tmp_path,markup),tmp_path/"ui",chromium)) as app:
        assert not app.scan()["tables"][0]["complete"]


@pytest.mark.parametrize("text",["No results found","No records found. Add a filter.","No data. Add a filter."])
def test_search_notice_never_counts_as_zero(tmp_path,chromium,text):
    markup=f"<table><tr><th>Code</th><th>Name</th></tr><tr><td colspan=2>{text}</td></tr></table>"
    with closing(driver()(page(tmp_path,markup),tmp_path/"ui",chromium)) as app:
        assert not app.scan()["tables"][0]["complete"]
