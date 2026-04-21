from wiki_compiler.sources.converters.confluence_xhtml import (
    extract_internal_link_ids,
    xhtml_to_markdown,
)


def test_headings_and_paragraphs():
    xhtml = "<h1>Title</h1><p>Hello <strong>world</strong>.</p>"
    out = xhtml_to_markdown(xhtml)
    assert "# Title" in out
    assert "Hello **world**." in out


def test_code_macro_with_language():
    xhtml = (
        '<ac:structured-macro ac:name="code">'
        '<ac:parameter ac:name="language">python</ac:parameter>'
        '<ac:plain-text-body><![CDATA[print("hi")]]></ac:plain-text-body>'
        "</ac:structured-macro>"
    )
    out = xhtml_to_markdown(xhtml)
    assert "```python" in out
    assert 'print("hi")' in out


def test_info_macro_becomes_blockquote():
    xhtml = (
        '<ac:structured-macro ac:name="info">'
        "<ac:rich-text-body><p>Be careful.</p></ac:rich-text-body>"
        "</ac:structured-macro>"
    )
    out = xhtml_to_markdown(xhtml)
    assert out.strip().startswith("> ")
    assert "Be careful." in out


def test_ac_link_to_page_preserves_id():
    xhtml = (
        '<ac:link><ri:page ri:content-title="Other" ri:content-id="12345" />'
        "<ac:plain-text-link-body>See Other</ac:plain-text-link-body></ac:link>"
    )
    out = xhtml_to_markdown(xhtml)
    assert "[See Other](confluence://page/12345)" in out


def test_internal_link_ids_extracted():
    xhtml = (
        '<p>See <ac:link><ri:page ri:content-id="111" /></ac:link> '
        'and <ac:link><ri:page ri:content-id="222" /></ac:link>.</p>'
    )
    assert extract_internal_link_ids(xhtml) == ["111", "222"]


def test_table_rendered_as_pipes():
    xhtml = (
        "<table><tbody>"
        "<tr><th>Col A</th><th>Col B</th></tr>"
        "<tr><td>a1</td><td>b1</td></tr>"
        "</tbody></table>"
    )
    out = xhtml_to_markdown(xhtml)
    assert "| Col A | Col B |" in out
    assert "| a1 | b1 |" in out


def test_unordered_list():
    xhtml = "<ul><li>First</li><li>Second</li></ul>"
    out = xhtml_to_markdown(xhtml)
    assert "- First" in out
    assert "- Second" in out


def test_unknown_macro_preserved_as_tagged_blockquote():
    xhtml = (
        '<ac:structured-macro ac:name="jira">'
        "<ac:rich-text-body><p>PROJ-123</p></ac:rich-text-body>"
        "</ac:structured-macro>"
    )
    out = xhtml_to_markdown(xhtml)
    assert "[macro: jira]" in out
    assert "PROJ-123" in out


def test_expand_macro_flattens_with_bold_title():
    xhtml = (
        '<ac:structured-macro ac:name="expand">'
        '<ac:parameter ac:name="title">Click to reveal</ac:parameter>'
        "<ac:rich-text-body><p>The secret.</p></ac:rich-text-body>"
        "</ac:structured-macro>"
    )
    out = xhtml_to_markdown(xhtml)
    assert "**Click to reveal**" in out
    assert "The secret." in out
    assert "[macro: expand]" not in out


def test_expand_macro_without_title_flattens_body_only():
    xhtml = (
        '<ac:structured-macro ac:name="expand">'
        "<ac:rich-text-body><p>Just content.</p></ac:rich-text-body>"
        "</ac:structured-macro>"
    )
    out = xhtml_to_markdown(xhtml)
    assert "Just content." in out
    assert "[macro: expand]" not in out


def test_aura_inline_button_stripped():
    xhtml = (
        '<p>Before <ac:structured-macro ac:name="aura-inline-button">'
        '<ac:parameter ac:name="config">base64blob==</ac:parameter>'
        "</ac:structured-macro> after.</p>"
    )
    out = xhtml_to_markdown(xhtml)
    assert "base64blob" not in out
    assert "aura-inline-button" not in out
    assert "Before" in out and "after." in out


def test_toc_macro_stripped():
    xhtml = '<ac:structured-macro ac:name="toc" /><p>Content</p>'
    out = xhtml_to_markdown(xhtml)
    assert "toc" not in out.lower()
    assert "Content" in out


def test_empty_input_returns_empty_string():
    assert xhtml_to_markdown("") == ""
    assert extract_internal_link_ids("") == []
