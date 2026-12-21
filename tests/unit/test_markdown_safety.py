from ultraprendizado.main import _clock, _duration, _markdown, _pct, _redirect


def test_markdown_renderer_escapes_raw_html_from_llm_or_user():
    rendered = str(_markdown("<script>alert('xss')</script>\n\n**negrito** e <img src=x onerror=alert(1)>"))
    assert "<script>" not in rendered and "<img" not in rendered
    assert "&lt;script&gt;" in rendered
    assert "<strong>negrito</strong>" in rendered


def test_markdown_renderer_blocks_javascript_links_and_supports_tables():
    rendered = str(_markdown("[clique](javascript:alert(1))"))
    assert "javascript:" not in rendered or 'href="javascript' not in rendered
    table = str(_markdown("| A | B |\n|---|---|\n| 1 | 2 |"))
    assert "<table>" in table and "<th>A</th>" in table


def test_template_format_helpers():
    assert _pct(0.756) == "76%" and _pct(None) == "0%"
    assert _clock(0) == "00:00" and _clock(125) == "02:05" and _clock(3725) == "1:02:05"
    assert _duration(45) == "45s" and _duration(125) == "2m 05s" and _duration(None) == "—"


def test_redirect_encodes_query_params_and_merges_with_existing_query():
    response = _redirect("/cursos/abc", notice="Curso criado com sucesso!")
    assert response.status_code == 303
    assert response.headers["location"].startswith("/cursos/abc?notice=")
    existing = _redirect("/sessao/a/b?item=q-001", error="Erro aqui")
    assert existing.headers["location"].startswith("/sessao/a/b?item=q-001&error=")
    plain = _redirect("/x")
    assert plain.headers["location"] == "/x"
