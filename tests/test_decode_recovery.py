"""Recuperação do áudio MPEG-H quando o decodificador para no meio: o resto é decodificado e emendado, com a duração total pedida.
Sem ffmpeg, MP4Box nem mpeghDecoder: os três viram dublês que só criam arquivos e registram os comandos."""
import subprocess

import pytest

import dtv_tools as d


class _A:
    drc_effect, target_loudness, uim_version, sleep_mode = 0, None, 0, 0


@pytest.fixture
def env(tmp_path, monkeypatch):
    class E:
        cmds, tail_secs, split_ok, merge_rc = [], 4.0, True, 0

    e = E()
    e.cmds = []

    def fake_splitx(mp4box, audio, start, end, out):
        e.split = (start, end)
        if e.split_ok:
            out.write_bytes(b"x" * 500)
        return e.split_ok

    def fake_sp_run(cmd, *a, **k):
        e.cmds.append(cmd)
        if cmd[0] == "DEC":
            open(cmd[cmd.index("-of") + 1], "wb").write(b"t" * 500)
        elif cmd[0] == "FFMPEG" and e.merge_rc == 0:
            open(cmd[-1], "wb").write(b"merged" * 50)
        return subprocess.CompletedProcess(cmd, e.merge_rc if cmd[0] == "FFMPEG" else 0, "", "")

    monkeypatch.setattr(d, "mp4box_splitx", fake_splitx)
    monkeypatch.setattr(d, "sp_run", fake_sp_run)
    monkeypatch.setattr(d, "action_script_for_target", lambda *a, **k: False)
    monkeypatch.setattr(d, "wav_info", lambda p, **k: (e.tail_secs if ".tail" in str(p) else 4.0, 3))
    e.wav = tmp_path / "a.wav"
    e.wav.write_bytes(b"head" * 100)
    e.run = lambda **kw: d._decode_rest_and_merge("DEC", "FFMPEG", "MP4Box", tmp_path / "in.mp4", e.wav, 2, None, [], None, None, None, 10.0, _A(), **kw)
    e.tmp = tmp_path
    return e


def _merge_cmd(e):
    return next(c for c in e.cmds if c[0] == "FFMPEG")


@pytest.mark.parametrize("resume,head,inputs,silence", [(6.0, True, 3, 2.0), (4.01, True, 2, None), (3.0, False, 2, 3.0)])
def test_decode_rest_and_merge_composes_head_gap_and_rest(env, resume, head, inputs, silence):
    assert env.run(resume_sec=resume, head_wav=env.wav if head else None, head_secs=4.0)
    cm = _merge_cmd(env)
    fc = cm[cm.index("-filter_complex") + 1]
    assert f"concat=n={inputs}" in fc and fc.startswith("[0:a][1:a]")
    assert cm[cm.index("-t", cm.index("-filter_complex")) + 1] == "10.000"           # duração total pedida
    lavfi = [cm[i + 3] for i, x in enumerate(cm) if x == "lavfi"]
    assert (silence is None) == (not lavfi)
    if silence is not None:
        assert cm[cm.index("lavfi") + 2] == f"{silence:.3f}"                         # o buraco entre o que foi decodificado e o resto
    assert env.split == (resume, 20.0)                                              # o resto começa em resume_sec e vai além do fim
    assert env.wav.read_bytes().startswith(b"merged")                               # o resultado substitui o WAV
    assert not [p for p in env.tmp.iterdir() if ".tail" in p.name or ".merged" in p.name]


def test_decode_rest_and_merge_keeps_wav_when_anything_fails(env):
    before = env.wav.read_bytes()
    env.tail_secs = 0.2                                                             # resto curto demais para valer
    assert not env.run(resume_sec=6.0, head_wav=env.wav, head_secs=4.0)
    env.tail_secs, env.split_ok = 4.0, False                                        # não conseguiu separar o trecho
    assert not env.run(resume_sec=6.0, head_wav=env.wav, head_secs=4.0)
    env.split_ok, env.merge_rc = True, 1                                            # a junção falhou
    assert not env.run(resume_sec=6.0, head_wav=env.wav, head_secs=4.0)
    assert env.wav.read_bytes() == before
    assert not [p for p in env.tmp.iterdir() if ".tail" in p.name or ".merged" in p.name]
