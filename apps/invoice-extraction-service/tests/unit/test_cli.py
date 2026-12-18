import pytest

from invoice_extraction_service import cli, wiring

pytestmark = pytest.mark.covers("T-008", "US-01", "FR-OUT-03", "NFR-17", "NFR-18", "FR-ING-01")


def _run(monkeypatch, tmp_path, client, files):
    folder = tmp_path / "in"
    folder.mkdir()
    for name, data in files.items():
        (folder / name).write_bytes(data)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-0000000000")  # pragma: allowlist secret
    monkeypatch.setattr(wiring, "make_client", lambda settings: client)
    return cli.main(["--input", str(folder), "--output", str(tmp_path / "out")])


def test_progress_lines_in_words_and_exit_0(
    monkeypatch, tmp_path, capsys, fake_client, messages, valid_input, make_pdf
):
    code = _run(
        monkeypatch, tmp_path, fake_client(messages.tool(valid_input)), {"acme.pdf": make_pdf(), "notes.docx": b"x"}
    )
    out = capsys.readouterr().out
    assert code == 0
    assert "notes.docx: skipped" in out
    assert "acme.pdf: valid" in out
    assert "1 valid, 0 need review, 0 errors" in out


def test_review_reasons_are_listed(monkeypatch, tmp_path, capsys, fake_client, messages, make_pdf):
    code = _run(monkeypatch, tmp_path, fake_client(messages.make([], stop_reason="max_tokens")), {"a.pdf": make_pdf()})
    assert code == 0
    assert "a.pdf: needs review (TRUNCATED)" in capsys.readouterr().out


def test_api_error_gives_exit_1(monkeypatch, tmp_path, capsys, fake_client, make_pdf):
    import anthropic
    import httpx2

    error = anthropic.APIConnectionError(request=httpx2.Request("POST", "https://api.anthropic.com/v1/messages"))
    assert _run(monkeypatch, tmp_path, fake_client(error), {"a.pdf": make_pdf()}) == 1


def test_missing_key_and_bad_input_give_exit_2(monkeypatch, tmp_path, capsys):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    (tmp_path / "in").mkdir()
    assert cli.main(["--input", str(tmp_path / "in"), "--output", str(tmp_path / "o")]) == 2
    assert "ANTHROPIC_API_KEY is not set" in capsys.readouterr().err
    assert cli.main(["--input", str(tmp_path / "missing"), "--output", str(tmp_path / "o")]) == 2


def test_no_cli_flag_accepts_an_api_key():
    flags = {a for action in cli.build_parser()._actions for a in action.option_strings}
    assert not any("key" in f for f in flags)
