from datetime import datetime

import pytest

from dtv_rec import planner

S = {"id": "a", "ativo": True, "nome": "SP2", "canal_id": "urn:g", "canal_nome": "Globo", "data": "2026-12-01", "dias": [], "ini": "19:10",
     "fim": "19:40", "antes": 2, "depois": 5}


def dt(s):
    return datetime.fromisoformat(s)


def test_window_has_folgas_and_tune_lead():
    w = planner.next_window(S, dt("2026-12-01 10:00"), 30)
    assert w["rec_start"] == dt("2026-12-01 19:08") and w["rec_end"] == dt("2026-12-01 19:45")
    assert w["tune_at"] == dt("2026-12-01 19:07:30")


def test_single_schedule_is_over_after_rec_end():
    assert planner.next_window(S, dt("2026-12-01 19:45"), 30) is None
    assert planner.next_window(S, dt("2026-12-01 19:44:59"), 30) is not None


def test_weekly_days_start_from_date_and_skip_others():
    s = dict(S, dias=[1, 2, 3, 4, 5], data="2026-12-01")          # seg a sex; 01/12/2026 é terça
    nxt = planner.next_window(s, dt("2026-12-04 20:00"), 30)       # sexta à noite -> segunda
    assert nxt["ini"] == dt("2026-12-07 19:10")
    assert planner.next_window(s, dt("2026-11-29 08:00"), 30)["ini"] == dt("2026-12-01 19:10")   # antes de `data`: começa em `data`


def test_crossing_midnight_and_in_progress_occurrence():
    s = dict(S, ini="23:30", fim="00:30", depois=0, antes=0)
    w = planner.next_window(s, dt("2026-12-02 00:10"), 30)         # já passou da meia-noite: ainda é a ocorrência de ontem
    assert w["ini"] == dt("2026-12-01 23:30") and w["fim"] == dt("2026-12-02 00:30")


def test_conflict_only_between_different_channels_and_includes_lead():
    # S grava até 19:45. Outro canal só pode sintonizar depois disso: início - folga - 30 s precisa ser >= 19:45.
    tight = dict(S, id="b", canal_id="urn:o", canal_nome="Outro", ini="19:45", fim="20:30", antes=0, depois=0)    # sintonia 19:44:30 < 19:45
    ok = dict(S, id="c", canal_id="urn:o", canal_nome="Outro", ini="19:46", fim="20:30", antes=0, depois=0)       # sintonia 19:45:30
    now = dt("2026-12-01 10:00")
    hit = planner.find_conflict(tight, [S], now, 30)
    assert hit and hit[0]["id"] == "a"
    assert planner.find_conflict(ok, [S], now, 30) is None


def test_same_channel_never_conflicts_and_disabled_is_ignored():
    same = dict(S, id="b", ini="19:30", fim="20:00")
    assert planner.find_conflict(same, [S], dt("2026-12-01 10:00"), 30) is None
    off = dict(S, ativo=False)
    other = dict(S, id="b", canal_id="urn:o", ini="19:30", fim="20:00")
    assert planner.find_conflict(other, [off], dt("2026-12-01 10:00"), 30) is None


@pytest.mark.parametrize("patch,msg", [({"nome": " "}, "nome"), ({"canal_id": ""}, "canal"), ({"ini": "25:00"}, "Horário"),
                                       ({"fim": "19:10"}, "iguais"), ({"data": "2026-13-01"}, "Data"), ({"dias": [7]}, "Dias"),
                                       ({"antes": 500}, "folga"), ({"depois": "x"}, "Folga")])
def test_validate_rejects(patch, msg):
    with pytest.raises(ValueError, match=msg):
        planner.validate(dict(S, **patch))


def test_validate_cleans():
    s = planner.validate(dict(S, nome="  SP2  ", dias=[3, 1, 3], antes="2"))
    assert s["nome"] == "SP2" and s["dias"] == [1, 3] and s["antes"] == 2


def test_winsw_xml_and_sc_parser():
    from dtv_rec import winsvc
    x = winsvc.build_xml(r"C:\Program Files\DTV & Tools\DTV-Tools.exe", "--rec serve", r"C:\Program Files\DTV & Tools", r"C:\Users\a b\AppData\Roaming\DTV\rec",
                         profile=r"C:\Users\a b")
    import xml.dom.minidom
    d = xml.dom.minidom.parseString(x)                                   # XML válido mesmo com & e espaços nos caminhos
    assert d.getElementsByTagName("id")[0].firstChild.data == "DTVRec"
    assert d.getElementsByTagName("name")[0].firstChild.data == "DTV+ Recording Server"
    assert "DTV &amp; Tools" in x and "<stoptimeout>120 sec</stoptimeout>" in x
    assert 'action="restart"' in x and "<password>" not in x and "<serviceaccount>" not in x      # conta local do sistema: sem senha
    env = {e.getAttribute("name"): e.getAttribute("value") for e in d.getElementsByTagName("env")}
    assert env["DTV_REC_HOME"].endswith("DTV\\rec") and env["PATH"] and env["USERPROFILE"] == r"C:\Users\a b"
    assert env["ANDROID_USER_HOME"].endswith(".android")                                          # a chave do adb é a do usuário, não a do sistema
    x2 = winsvc.build_xml("x.exe", "serve", ".", "h", account=r".\ana", profile=r"C:\Users\ana")
    assert "<username>.\\ana</username>" in x2 and "USERPROFILE" not in x2                         # conta própria: o perfil já é dela
    assert winsvc.parse_sc_state("SERVICE_NAME: DTVRec\n  STATE : 4  RUNNING") == "running"
    assert winsvc.parse_sc_state("STATE              : 1  STOPPED") == "stopped"
    ptbr = "SERVICE_NAME: DTVRec\n        TIPO               : 10  WIN32_OWN_PROCESS\n        ESTADO             : 4  RUNNING\n"
    assert winsvc.parse_sc_state(ptbr) == "running"                                               # a linha TYPE/TIPO não é o estado
    assert winsvc.parse_sc_state("STATE : 2  START_PENDING") == "starting" and winsvc.parse_sc_state("") == "other"
    assert winsvc.parse_sc_state("[SC] EnumQueryServicesStatus:OpenService FAILED 1060:") == "absent"
